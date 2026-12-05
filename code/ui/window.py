"""Create the native window. The page is one in-memory HTML string: no local web server,
no open port, and no network access from the page (see its Content-Security-Policy)."""
from __future__ import annotations

import base64
import sys
from pathlib import Path

import webview

from code.ui.bridge import Bridge

BACKGROUND = {"light": "#FFFFFF", "dark": "#09090B"}


def build_html(root: Path, theme: str) -> str:
    ui = root / "assets" / "ui"
    css = (ui / "styles.css").read_text(encoding="utf-8")
    for placeholder, name in (("__INTER__", "inter.woff2"), ("__MONO__", "jetbrains-mono.woff2")):
        data = base64.b64encode((root / "assets" / "fonts" / name).read_bytes()).decode("ascii")
        css = css.replace(placeholder, f"data:font/woff2;base64,{data}")
    html = (ui / "index.html").read_text(encoding="utf-8")
    return (html.replace("__THEME__", "dark" if theme == "dark" else "light")
            .replace("/*__CSS__*/", css)
            .replace("/*__JS__*/", (ui / "app.js").read_text(encoding="utf-8")))


class Dialogs:
    def __init__(self):
        self.window = None

    def _ask(self, kind: str, **options):
        # pywebview 5 uses module constants, pywebview 6 an enum.
        enum = getattr(webview, "FileDialog", None)
        value = getattr(enum, kind) if enum else getattr(webview, f"{kind}_DIALOG")
        result = self.window.create_file_dialog(value, **options)
        if isinstance(result, (list, tuple)):
            result = result[0] if result else None
        return str(result) if result else None

    def folder(self):
        return self._ask("FOLDER")

    def open_archive(self):
        return self._ask("OPEN", file_types=("Archives (*.zip;*.rar;*.7z)", "All files (*.*)"))

    def save_archive(self, name: str):
        return self._ask("SAVE", save_filename=name)


def _log_loaded(window, log_file: Path) -> None:
    """Record which engine drew the page and whether it has content (helps diagnose a white window)."""
    try:
        children = window.evaluate_js("document.body ? document.body.children.length : -1")
        line = f"renderer={getattr(webview, 'renderer', '?')} body_children={children}\n"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(line, encoding="utf-8")
    except Exception:  # diagnostics must never break startup
        pass


def run(root: Path, data_dir: Path | None = None) -> None:
    dialogs = Dialogs()
    bridge = Bridge(root, data_dir or root / "data", dialogs)
    theme = bridge.state()["theme"]
    window = webview.create_window(
        "Acode", html=build_html(root, theme), js_api=bridge, width=1380, height=860,
        min_size=(940, 600), background_color=BACKGROUND[theme], text_select=True)
    dialogs.window = window
    window.events.closing += lambda: bridge._shutdown()
    log_file = (data_dir or root / "data") / "logs" / "ui.log"
    window.events.loaded += lambda: _log_loaded(window, log_file)
    # Force WebView2 on Windows; the legacy fallback engine cannot render this page.
    webview.start(gui="edgechromium" if sys.platform == "win32" else None)
