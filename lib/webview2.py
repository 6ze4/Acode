"""Detect and install the Microsoft Edge WebView2 Runtime (Windows only, standard library only).

Without this runtime pywebview opens an empty white window, so both setup.py and main.py
check for it before anything else.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
BOOTSTRAPPER_URL = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
DOWNLOAD_PAGE = "https://developer.microsoft.com/microsoft-edge/webview2/"


def is_installed() -> bool:
    """Microsoft's documented registry check for the WebView2 Evergreen Runtime."""
    if sys.platform != "win32":
        return True
    import winreg

    key = rf"Microsoft\EdgeUpdate\Clients\{GUID}"
    for hive, path in ((winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\{key}"),
                       (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\{key}"),
                       (winreg.HKEY_CURRENT_USER, rf"Software\{key}")):
        try:
            with winreg.OpenKey(hive, path) as handle:
                if winreg.QueryValueEx(handle, "pv")[0] not in ("", "0.0.0.0"):
                    return True
        except OSError:
            continue
    return False


def install(timeout: int = 900) -> bool:
    """Download Microsoft's small bootstrapper and run it silently. True when the runtime exists afterwards."""
    if sys.platform != "win32":
        return True
    target = Path(tempfile.gettempdir()) / "MicrosoftEdgeWebview2Setup.exe"
    try:
        with urllib.request.urlopen(BOOTSTRAPPER_URL, timeout=60) as response:
            target.write_bytes(response.read())
        subprocess.run([str(target), "/silent", "/install"], timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        try:
            target.unlink()
        except OSError:
            pass
    return is_installed()
