"""Archive workspaces: open an archive as an editable project, then pack the result."""
from __future__ import annotations

import time
from pathlib import Path

from lib.archive import ArchiveError, create_archive, extract_archive
from lib.fsutil import read_json, write_json
from lib.scanner import build_tree


class ArchiveWorkspace:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "workspaces"

    def open(self, archive: Path) -> tuple[Path, str]:
        """Extract into a fresh workspace. Returns (project folder, file index)."""
        archive = Path(archive).resolve()
        base = self.root / f"{archive.stem}-{time.strftime('%Y%m%d-%H%M%S')}"
        folder, counter = base, 1
        while folder.exists():
            counter += 1
            folder = base.with_name(f"{base.name}-{counter}")
        project = folder / "project"
        extract_archive(archive, project)
        write_json(folder / "manifest.json", {"source": str(archive)})
        return project, build_tree(project)

    def source_of(self, project: Path) -> Path | None:
        manifest = read_json(Path(project).parent / "manifest.json")
        return Path(manifest["source"]) if manifest else None

    def repack(self, project: Path, output: Path) -> Path:
        source = self.source_of(project)
        if source and Path(output).resolve() == source:
            raise ArchiveError("Choose a new file name; the original archive is never overwritten.")
        return create_archive(project, output)
