"""Offline tests with a fake API. Run from the Acode folder:
    python -m unittest discover -s tests -v
"""
import json
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if "code" in sys.modules and not hasattr(sys.modules["code"], "__path__"):
    del sys.modules["code"]

import httpx

from code.agent import LaneRunner
from code.checkpoint import CheckpointManager, TaskState, new_lane
from code.compressor import ContextCompressor
from code.config import AppConfig, ConfigStore, ModelSlot, ProviderConfig
from code.failover import FailoverManager
from code.model_catalog import categorize, detect_tier, vendor_of
from code.orchestrator import Orchestrator, parse_plan
from code.providers import ProviderClient, to_anthropic
from code.session_log import SessionLog
from code.skills import SkillLibrary
from code.tools import ToolExecutor, Workspace
from code.ui.bridge import Bridge
from lib.archive import ArchiveError, create_archive, extract_archive, read_entry
from lib.fsutil import PathEscapeError, safe_join
from lib.terminal import is_dangerous, run_command


def reply(content="", calls=()):
    message = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = [{"id": f"c{time.monotonic_ns()}_{i}", "type": "function",
                                  "function": {"name": n, "arguments": json.dumps(a)}}
                                 for i, (n, a) in enumerate(calls)]
    return httpx.Response(200, json={"choices": [{"message": message, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 100, "completion_tokens": 20}})


class FakeModels:
    """Behaves like the four roles. `failures[(model)]` is a status code that model returns."""

    def __init__(self, plan=None, failures=None, builder=None):
        self.plan = plan or [
            {"id": "a", "title": "Greeting", "instructions": "write greet.txt", "files": ["greet.txt"]},
            {"id": "b", "title": "Farewell", "instructions": "write bye.txt", "files": ["bye.txt"]}]
        self.failures = failures or {}
        self.builder = builder
        self.requests = []
        self.lock = threading.Lock()

    def __call__(self, request):
        body = json.loads(request.content)
        model, system = body["model"], body["messages"][0]["content"]
        role = next(r for r in ("SCOUT", "ARCHITECT", "BUILDER", "AGGREGATOR", "Rules") if r in system)
        user = body["messages"][1]["content"]
        done = any(m["role"] == "tool" for m in body["messages"])
        with self.lock:
            self.requests.append((model, role, user, body))
        if model in self.failures:
            return httpx.Response(self.failures[model], text=f"no credits for {model}")
        if role == "SCOUT":
            return reply("DIGEST: app.py has greet()")
        if role == "ARCHITECT":
            return reply(calls=[("submit_plan", {"summary": "two files", "subtasks": self.plan})])
        if role == "AGGREGATOR":
            return reply("Merged cleanly.")
        if self.builder:
            return self.builder(body, user, done)
        if done or "State Digest" in user:
            return reply("Sub-task done.")
        target = "greet.txt" if "write greet.txt" in user else "bye.txt"
        return reply(calls=[("write_file", {"path": target, "content": "ok\n"})])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.project = self.dir / "project"
        self.project.mkdir()
        (self.project / "app.py").write_bytes(b"def greet():\r\n    return 'hi'\r\n")

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, handler, slots=None):
        store = ConfigStore(self.dir / "data")
        store.config.providers = [
            ProviderConfig(name, "openai", f"https://{name}.test/v1", f"key-{name}-secret",
                           priority=i, enabled=True) for i, name in enumerate(("alpha", "beta"), 1)]
        store.config.slots = slots or [
            ModelSlot("alpha", "big", "architect"), ModelSlot("alpha", "mid-a", "builder"),
            ModelSlot("beta", "mid-b", "builder"), ModelSlot("beta", "tiny", "scout")]
        self.events = []
        checkpoints = CheckpointManager(self.dir / "data")
        runner = LaneRunner(store, FailoverManager(store.endpoints, ProviderClient(httpx.MockTransport(handler))),
                            checkpoints, SkillLibrary(ROOT / "skills"),
                            SessionLog(self.dir / "logs", store.secrets),
                            lambda k, p: self.events.append((k, p)), lambda q: True)
        return Orchestrator(runner)

    def run_task(self, orchestrator, goal="Add greeting and farewell files"):
        return orchestrator.run(orchestrator.new_task(self.project, goal))


class PipelineTests(Base):
    def test_four_stages_use_the_right_tiers(self):
        fake = FakeModels()
        state = self.run_task(self.make(fake))
        self.assertEqual(state.status, "completed", state.last_error)
        roles = {role: model for model, role, _, _ in fake.requests}
        self.assertEqual((roles["SCOUT"], roles["ARCHITECT"]), ("tiny", "big"))
        self.assertEqual({m for m, r, _, _ in fake.requests if r == "BUILDER"}, {"mid-a", "mid-b"})
        self.assertEqual(state.result, "Merged cleanly.")
        planner = next(body for _, role, _, body in fake.requests if role == "ARCHITECT")
        self.assertEqual([t["function"]["name"] for t in planner["tools"]], ["submit_plan"])
        self.assertIn("DIGEST", planner["messages"][1]["content"])
        self.assertNotIn("return 'hi'", planner["messages"][1]["content"])
        self.assertEqual(sorted(state.modified_files), ["bye.txt", "greet.txt"])

    def test_builder_errors_are_reassigned_within_the_tier(self):
        for status in (429, 402, 503):
            for name in ("greet.txt", "bye.txt"):
                (self.project / name).unlink(missing_ok=True)
            fake = FakeModels(failures={"mid-a": status})
            state = self.run_task(self.make(fake))
            self.assertEqual(state.status, "completed", state.last_error)
            self.assertTrue((self.project / "greet.txt").is_file())
            self.assertEqual({state.lanes[t]["endpoint"] for t in ("t1", "t2")}, {"beta::mid-b"})
            self.assertTrue(any(k == "failover" and "reassigned" in p["message"] for k, p in self.events))

    def test_midtask_failure_keeps_completed_work(self):
        seen = []

        def builder(body, user, done):
            seen.append(body["model"])
            if body["model"] == "mid-a":
                if not done:
                    return reply(calls=[("write_file", {"path": "greet.txt", "content": "ok\n"})])
                return httpx.Response(402, text="empty")
            self.assertIn("write_file greet.txt -> ok", user)
            self.assertIn("Next Step", user)
            return reply("Done.")

        fake = FakeModels(plan=[{"id": "a", "title": "T", "instructions": "x", "files": ["greet.txt"]}],
                          builder=builder)
        state = self.run_task(self.make(fake))
        self.assertEqual(state.status, "completed", state.last_error)
        self.assertEqual(seen, ["mid-a", "mid-a", "mid-b"])
        self.assertEqual(len(state.lanes["t1"]["completed_steps"]), 1)
        self.assertNotIn("merge", state.lanes, "one clean sub-task needs no merge call")

    def test_resume_reruns_only_unfinished_subtasks(self):
        broken = {"on": True}

        def builder(body, user, done):
            if "Farewell" in user.split("## Your sub-task:")[-1][:40] and broken["on"]:
                return httpx.Response(400, text="rejected")
            if done:
                return reply("Done.")
            target = "greet.txt" if "write greet.txt" in user else "bye.txt"
            return reply(calls=[("write_file", {"path": target, "content": "ok\n"})])

        fake = FakeModels(builder=builder)
        orchestrator = self.make(fake)
        orchestrator.store.project(self.project).failover_enabled = False
        state = self.run_task(orchestrator)
        self.assertEqual(state.status, "failed")
        self.assertEqual(state.lanes["t1"]["status"], "completed")
        saved = orchestrator.checkpoints.resumable(self.project)
        broken["on"] = False
        before = len(fake.requests)
        resumed = orchestrator.run(saved)
        self.assertEqual(resumed.status, "completed", resumed.last_error)
        self.assertEqual({r for _, r, _, _ in fake.requests[before:]}, {"BUILDER", "AGGREGATOR"})

    def test_parallel_builders_overlap_only_with_disjoint_files(self):
        for files, expected in (((["greet.txt"], ["bye.txt"]), 2), ((["same.txt"], ["same.txt"]), 1)):
            active, peak, lock = [0], [0], threading.Lock()

            def builder(body, user, done):
                with lock:
                    active[0] += 1
                    peak[0] = max(peak[0], active[0])
                time.sleep(0.25)
                with lock:
                    active[0] -= 1
                return reply("Done.")

            plan = [{"id": str(i), "title": f"T{i}", "instructions": "x", "files": f} for i, f in enumerate(files)]
            state = self.run_task(self.make(FakeModels(plan=plan, builder=builder)))
            self.assertEqual(state.status, "completed", state.last_error)
            self.assertEqual(peak[0], expected)

    def test_syntax_errors_go_to_the_architect_and_block_success(self):
        def builder(body, user, done):
            if done:
                return reply("Done.")
            return reply(calls=[("write_file", {"path": "broken.py", "content": "def (:\n"})])

        fake = FakeModels(plan=[{"id": "a", "title": "T", "instructions": "x", "files": ["broken.py"]}],
                          builder=builder)
        state = self.run_task(self.make(fake))
        self.assertEqual(state.status, "failed")
        self.assertIn("broken.py", state.last_error)
        self.assertIn("big", {m for m, r, _, _ in fake.requests if r == "AGGREGATOR"})

    def test_single_model_runs_solo(self):
        fake = FakeModels(builder=lambda body, user, done: reply("Done."))
        orchestrator = self.make(fake, [ModelSlot("alpha", "mid-a", "builder")])
        state = self.run_task(orchestrator)
        self.assertEqual((state.mode, state.status, len(fake.requests)), ("solo", "completed", 1))

    def test_all_models_failing_keeps_a_checkpoint_without_keys(self):
        fake = FakeModels(failures={m: 401 for m in ("big", "mid-a", "mid-b", "tiny")})
        orchestrator = self.make(fake)
        state = self.run_task(orchestrator)
        self.assertEqual(state.status, "failed")
        checkpoint = orchestrator.checkpoints.path(self.project)
        self.assertEqual(checkpoint.name, "checkpoint.json")
        for path in (checkpoint, orchestrator.runner.log.path):
            self.assertNotIn("key-alpha-secret", path.read_text())


class CatalogTests(unittest.TestCase):
    def test_vendors_and_tiers(self):
        cases = {"anthropic/claude-opus-4": "Anthropic / Claude", "gpt-4o": "OpenAI / GPT",
                 "google/gemma-3": "Google / Gemini", "groq/llama-3.3-70b": "Meta / Llama",
                 "z-ai/glm-4.6": "Zhipu / GLM", "moonshotai/kimi-k2": "Moonshot / Kimi",
                 "acme/thing": "Other / Custom"}
        for model, vendor in cases.items():
            self.assertEqual(vendor_of(model), vendor, model)
        self.assertEqual(detect_tier("gemini-2.5-pro"), "architect")
        self.assertEqual(detect_tier("o4-mini"), "scout")
        self.assertEqual(detect_tier("qwen3-coder"), "builder")
        self.assertEqual(categorize(["text-embedding-3", "gpt-4o"])[0]["models"], [{"id": "gpt-4o", "tier": "builder"}])

    def test_plan_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary, tasks = parse_plan({"__text__": 'ok {"summary":"s","subtasks":[{"id":"x","title":"t",'
                                         '"instructions":"i","files":["a.py"],"depends_on":["y"]}]}'}, Path(tmp))
            self.assertEqual((summary, tasks[0]["id"], tasks[0]["depends_on"]), ("s", "t1", []))
            for bad in ({"subtasks": []}, {"subtasks": [{"instructions": "i", "files": ["../x"]}]}):
                with self.assertRaises(ValueError):
                    parse_plan(bad, Path(tmp))


class ConfigAndBridgeTests(Base):
    def test_version_1_config_is_migrated(self):
        data = self.dir / "data"
        data.mkdir()
        (data / "config.json").write_text(json.dumps({"providers": [
            {"name": "old", "base_url": "https://o.test", "api_key": "k", "model": "claude-haiku", "enabled": True}]}))
        store = ConfigStore(data)
        self.assertEqual([(s.model, s.tier) for s in store.config.slots], [("claude-haiku", "scout")])

    def test_bridge_never_exposes_or_redirects_keys(self):
        sent = []

        def handler(request):
            sent.append((request.url.host, request.headers.get("authorization")))
            return httpx.Response(200, json={"data": [{"id": "gpt-4o"}]})

        bridge = Bridge(ROOT, self.dir / "data", None, ProviderClient(httpx.MockTransport(handler)))
        self.assertEqual([n for n in dir(bridge) if not n.startswith("_") and not callable(getattr(bridge, n))], [])
        settings = bridge.get_settings()
        settings["providers"][1].update(api_key="sk-very-secret", enabled=True)
        self.assertTrue(bridge.save_settings(settings)["ok"])
        again = bridge.get_settings()
        self.assertNotIn("sk-very-secret", json.dumps(again))
        self.assertTrue(again["providers"][1]["has_key"])
        self.assertTrue(bridge.fetch_models(again["providers"][1])["ok"])
        self.assertEqual(sent[-1][1], "Bearer sk-very-secret")
        again["providers"][1]["base_url"] = "https://elsewhere.test/v1"
        bridge.fetch_models(again["providers"][1])
        self.assertEqual(sent[-1], ("elsewhere.test", None))


class ToolSafetyTests(Base):
    def executor(self, state, lane, shared=None, approve=lambda q: False):
        return ToolExecutor(state, lane, shared or Workspace(CheckpointManager(self.dir / "d")), AppConfig(),
                            SkillLibrary(ROOT / "skills"), approve, lambda t: None, lambda p, d: None,
                            threading.Event(), [])

    def test_write_conflicts_are_refused(self):
        state = TaskState(project=str(self.project), goal="g")
        shared = Workspace(CheckpointManager(self.dir / "d"))
        one = self.executor(state, new_lane("t1", "a", "builder", "c"), shared)
        two = self.executor(state, new_lane("t2", "b", "builder", "c"), shared)
        two.execute("read_file", {"path": "app.py"})
        self.assertTrue(one.execute("write_file", {"path": "app.py", "content": "x = 1\n"})[1])
        result, ok = two.execute("write_file", {"path": "app.py", "content": "x = 2\n"})
        self.assertFalse(ok)
        self.assertIn("changed since", result)
        shared.claims["app.py"] = "t1"
        self.assertIn("being edited", two.execute("edit_file", {"path": "app.py", "old_text": "1", "new_text": "3"})[0])

    def test_interrupted_calls_and_approval(self):
        state = TaskState(project=str(self.project), goal="g")
        lane = new_lane("solo", "g", "builder", "ctx")
        lane["pending_call"] = {"summary": "run_command x"}
        self.assertIn("interrupted", ContextCompressor().build_brief(state, lane))
        result, ok = self.executor(state, lane).execute("run_command", {"command": "echo no"})
        self.assertFalse(ok)
        self.assertIn("declined", result)

    def test_paths_and_zip_slip(self):
        for bad in ("../x", "/etc/passwd", "a/../../x"):
            with self.assertRaises(PathEscapeError):
                safe_join(self.project, bad)
        evil = self.dir / "evil.zip"
        with zipfile.ZipFile(evil, "w") as zf:
            zf.writestr("../escape.txt", "x")
        with self.assertRaises(ArchiveError):
            extract_archive(evil, self.dir / "out")
        self.assertFalse((self.dir / "escape.txt").exists())

    def test_archive_round_trip_and_peek(self):
        for suffix in (".zip", ".7z"):
            packed = create_archive(self.project, self.dir / f"p{suffix}")
            self.assertIn("def greet", read_entry(packed, "app.py"))
            self.assertEqual(extract_archive(packed, self.dir / f"out{suffix}"), ["app.py"])

    def test_commands(self):
        result = run_command(f'"{sys.executable}" -c "print(42)"', self.project)
        self.assertEqual((result.exit_code, result.output.strip()), (0, "42"))
        slow = run_command(f'"{sys.executable}" -c "import time; time.sleep(30)"', self.project, timeout=1)
        self.assertTrue(slow.timed_out)
        self.assertTrue(is_dangerous("rm -rf /"))
        self.assertFalse(is_dangerous("python -m pytest"))

    def test_stdlib_code_names_survive(self):
        import pdb  # noqa: F401  (pdb imports `code`)
        import code
        self.assertTrue(hasattr(code, "InteractiveConsole"))

    def test_anthropic_conversion_merges_tool_results(self):
        wire = to_anthropic([
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "f.a:0", "name": "a", "arguments": {}}, {"id": "2", "name": "b", "arguments": {}}]},
            {"role": "tool", "tool_call_id": "f.a:0", "content": "x"},
            {"role": "tool", "tool_call_id": "2", "content": ""},
        ], "m")
        self.assertEqual([m["role"] for m in wire], ["user", "assistant", "user"])
        self.assertEqual(wire[1]["content"][0]["id"], "f_a_0")


if __name__ == "__main__":
    unittest.main()
