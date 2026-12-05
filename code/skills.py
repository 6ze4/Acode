"""Load Markdown skills with a small `key: value` front matter."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Skill:
    name: str
    description: str
    triggers: list[str]
    body: str


class SkillLibrary:
    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def all(self) -> dict[str, Skill]:
        skills: dict[str, Skill] = {}
        for path in sorted(self.folder.glob("*.md")):
            text = path.read_text(encoding="utf-8-sig")
            meta: dict[str, str] = {}
            match = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
            if match:
                meta = {k.strip(): v.strip() for k, _, v in
                        (line.partition(":") for line in match.group(1).splitlines())}
                text = text[match.end():]
            name = meta.get("name", path.stem)
            triggers = [t.strip().lower() for t in meta.get("triggers", "").split(",") if t.strip()]
            skills[name] = Skill(name, meta.get("description", ""), triggers, text.strip())
        return skills

    def index(self) -> str:
        return "\n".join(f"- {s.name}: {s.description}" for s in self.all().values())

    def matching(self, goal: str, limit: int = 2) -> list[Skill]:
        scored = []
        for skill in self.all().values():
            hits = sum(bool(re.search(rf"\b{re.escape(t)}", goal.lower())) for t in skill.triggers)
            if hits:
                scored.append((hits, skill))
        return [skill for _, skill in sorted(scored, key=lambda pair: -pair[0])[:limit]]
