"""Acode core engine.

The folder is named `code`, which is also a standard-library module (used by `pdb`).
To avoid breaking anything that does `import code`, the stdlib names are re-exported here.
"""
from __future__ import annotations

import importlib.util as _util
import sysconfig as _sysconfig
from pathlib import Path as _Path


def _reexport_stdlib_code() -> None:
    source = _Path(_sysconfig.get_path("stdlib")) / "code.py"
    spec = _util.spec_from_file_location("_stdlib_code", source)
    if spec is None or spec.loader is None or not source.is_file():
        return
    module = _util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in ("InteractiveInterpreter", "InteractiveConsole", "interact", "compile_command"):
        if hasattr(module, name):
            globals()[name] = getattr(module, name)


_reexport_stdlib_code()

__version__ = "2.0.0"
