#!/usr/bin/env python3
"""Acode interactive installer.  Run:  python setup.py   (add --yes to accept all defaults)

Creates .venv, installs requirements, writes data/config.json and adds a Desktop shortcut.
This is an installer script, not a setuptools packaging file.
"""
from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
VENV = ROOT / ".venv"
IS_WINDOWS = os.name == "nt"

from lib import webview2  # noqa: E402  (standard library only)


def say(message: str) -> None:
    print(f"[acode] {message}", flush=True)


def ask(question: str, default_yes: bool, assume: bool) -> bool:
    if assume:
        return default_yes
    reply = input(f"{question} [{'Y/n' if default_yes else 'y/N'}] ").strip().lower()
    return default_yes if not reply else reply.startswith("y")


def venv_python(windowed: bool = False) -> Path:
    if IS_WINDOWS:
        return VENV / "Scripts" / ("pythonw.exe" if windowed else "python.exe")
    return VENV / "bin" / "python"


def create_environment() -> None:
    if venv_python().exists():
        probe = subprocess.run([str(venv_python()), "-c", "import sys"], capture_output=True)
        if probe.returncode == 0:
            say("Virtual environment already exists.")
            return
    say("Creating virtual environment in .venv ...")
    venv.EnvBuilder(with_pip=True, clear=VENV.exists(), symlinks=not IS_WINDOWS).create(VENV)


def install_dependencies() -> None:
    say("Installing dependencies ...")
    subprocess.run([str(venv_python()), "-m", "pip", "install", "--disable-pip-version-check",
                    "-r", str(ROOT / "requirements.txt")], check=True)
    check = subprocess.run([str(venv_python()), "-c", "import webview"], capture_output=True, text=True)
    if check.returncode != 0:
        raise SystemExit(f"pywebview did not install correctly:\n{check.stderr[-600:]}")


def check_platform(assume: bool = False) -> None:
    if IS_WINDOWS and not webview2.is_installed():
        say("Microsoft Edge WebView2 Runtime was not found; without it Acode shows a blank white window.")
        if ask("Download and install it now?", True, assume) and webview2.install():
            say("WebView2 Runtime installed.")
        else:
            say("Not installed. Get it from " + webview2.DOWNLOAD_PAGE + " before starting Acode.")
    elif sys.platform.startswith("linux"):
        say("Linux note: pywebview also needs a GTK or Qt backend, e.g. "
            ".venv/bin/pip install 'pywebview[qt]'")


def initialise_config(assume: bool) -> None:
    sys.path.insert(0, str(ROOT))
    sys.modules.pop("code", None)  # make sure our package wins over the stdlib module
    from code.config import ConfigStore

    store = ConfigStore(ROOT / "data")
    store.save()  # writes the current format, migrating a version 1 file
    for folder in ("checkpoints", "logs", "workspaces"):
        (ROOT / "data" / folder).mkdir(parents=True, exist_ok=True)
    say(f"Configuration ready: {store.path}")
    if assume or not ask("Enter API keys now? (you can also do it inside the app)", False, assume):
        return
    for provider in store.config.providers:
        key = getpass.getpass(f"  {provider.name} API key (blank to skip, input hidden): ").strip()
        if key:
            provider.api_key, provider.enabled = key, True
    store.save()
    say("Saved. Pick models in Settings > Fetch models. Keys are plain text in data/config.json.")


def create_shortcut() -> None:
    main_py = ROOT / "main.py"
    if IS_WINDOWS:
        # Values travel through environment variables, so quotes in paths cannot break the script.
        script = (
            "$ErrorActionPreference='Stop';"
            "$desktop=[Environment]::GetFolderPath('Desktop');"
            "$shell=New-Object -ComObject WScript.Shell;"
            "$link=$shell.CreateShortcut((Join-Path $desktop 'Acode.lnk'));"
            "$link.TargetPath=$env:ACODE_PYTHON;"
            "$link.Arguments='\"'+$env:ACODE_MAIN+'\"';"
            "$link.WorkingDirectory=$env:ACODE_ROOT;"
            "$link.IconLocation=$env:ACODE_ICON;"
            "$link.Description='Acode AI coding agent';"
            "$link.Save()"
        )
        env = dict(os.environ, ACODE_PYTHON=str(venv_python(windowed=True)), ACODE_MAIN=str(main_py),
                   ACODE_ROOT=str(ROOT), ACODE_ICON=str(ROOT / "assets" / "acode.ico"))
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       env=env, check=True)
        say("Desktop shortcut 'Acode' created.")
        return
    desktop = Path.home() / "Desktop"
    desktop.mkdir(exist_ok=True)
    if sys.platform == "darwin":
        target = desktop / "Acode.command"
        target.write_text(f'#!/bin/sh\nexec "{venv_python()}" "{main_py}"\n', encoding="utf-8")
    else:
        target = desktop / "Acode.desktop"
        target.write_text(
            "[Desktop Entry]\nType=Application\nName=Acode\n"
            f'Exec="{venv_python()}" "{main_py}"\nPath={ROOT}\n'
            f"Icon={ROOT / 'assets' / 'acode.png'}\nTerminal=false\n", encoding="utf-8")
    target.chmod(0o755)
    say(f"Desktop launcher created: {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Install Acode")
    parser.add_argument("--yes", action="store_true", help="non-interactive, accept defaults")
    parser.add_argument("--no-shortcut", action="store_true")
    options = parser.parse_args()
    if sys.version_info < (3, 11):
        raise SystemExit("Acode needs Python 3.11 or newer.")
    say(f"Installing into {ROOT}")
    create_environment()
    install_dependencies()
    check_platform(options.yes)
    initialise_config(options.yes)
    if not options.no_shortcut and ask("Create a Desktop shortcut?", True, options.yes):
        try:
            create_shortcut()
        except (OSError, subprocess.CalledProcessError) as exc:
            say(f"Could not create the shortcut ({exc}). Launch with: {venv_python()} main.py")
    say(f"Done. Start Acode from the shortcut, or run: {venv_python()} main.py")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("\nSetup cancelled.")
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"Setup failed: {exc}")
