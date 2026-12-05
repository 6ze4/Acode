"""Acode entry point: opens the desktop webview window."""
from __future__ import annotations

import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def prepare_imports() -> None:
    sys.path.insert(0, str(ROOT))
    # If the stdlib `code` module was imported early (IDE, debugger), drop it so ours loads.
    loaded = sys.modules.get("code")
    if loaded is not None and not hasattr(loaded, "__path__"):
        del sys.modules["code"]


def report_crash(details: str) -> None:
    """pythonw.exe has no console, so write the error down and show it."""
    log = ROOT / "data" / "logs" / "crash.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(details, encoding="utf-8")
    if sys.stderr:
        print(details, file=sys.stderr)
    if sys.platform == "win32":  # a native box needs neither Tk nor WebView2
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, f"{details[-1200:]}\n\nSaved to {log}",
                                         "Acode could not start", 0x10)


def ensure_webview2() -> None:
    """Without the WebView2 runtime pywebview shows a blank white window, so fix that first."""
    from lib import webview2

    if webview2.is_installed():
        return
    import ctypes
    ask = ctypes.windll.user32.MessageBoxW(
        None, "Acode needs the Microsoft Edge WebView2 Runtime to draw its window, and it is not "
        "installed.\n\nDownload and install it now? (about 2 MB, internet required)",
        "Acode", 0x24)  # Yes/No + question icon
    if ask == 6 and webview2.install():
        return
    raise RuntimeError("Microsoft Edge WebView2 Runtime is missing. Install it from:\n"
                       + webview2.DOWNLOAD_PAGE + "\nthen start Acode again.")


def main() -> int:
    if sys.version_info < (3, 11):
        print("Acode needs Python 3.11 or newer.")
        return 1
    prepare_imports()
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Acode.Desktop")
        if sys.platform == "win32":
            ensure_webview2()
        from code.ui.window import run
        run(ROOT)
        return 0
    except Exception:
        report_crash(traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
