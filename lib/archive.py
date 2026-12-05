"""List, extract and create .zip / .7z / .rar archives with path-traversal protection.

Backends, in order of preference:
  .zip  zipfile (standard library)
  .7z   py7zr, then the 7-Zip command line, then patool
  .rar  7-Zip, then UnRAR, then patool (creating .rar needs WinRAR's `rar`)
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

SUPPORTED = (".zip", ".7z", ".rar")
MAX_TOTAL_BYTES = 4 * 1024**3
MAX_ENTRIES = 100_000


class ArchiveError(RuntimeError):
    pass


def is_archive(path: Path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED


def find_tool(*names: str) -> str | None:
    """Find a command-line tool on PATH or in the usual Windows install folders."""
    for name in names:
        found = shutil.which(name)
        if found:
            return found
        if os.name == "nt":
            for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
                for folder in ("7-Zip", "WinRAR"):
                    candidate = Path(base or "C:/Program Files") / folder / f"{name}.exe"
                    if candidate.is_file():
                        return str(candidate)
    return None


def _check_name(name: str) -> None:
    posix = PurePosixPath(name.replace("\\", "/"))
    first = posix.parts[0] if posix.parts else ""
    if posix.is_absolute() or ".." in posix.parts or ":" in first:
        raise ArchiveError(f"Unsafe path inside archive: {name}")


def _check_limits(count: int, total: int) -> None:
    if count > MAX_ENTRIES or total > MAX_TOTAL_BYTES:
        raise ArchiveError(f"Archive is too large to extract safely ({count} entries, {total} bytes)")


def _run(args: list[str], cwd: Path | None = None) -> str:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    result = subprocess.run(args, cwd=cwd, capture_output=True, stdin=subprocess.DEVNULL,
                            timeout=900, creationflags=flags)
    output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
    if result.returncode != 0:
        if "password" in output.lower() or "encrypted" in output.lower():
            raise ArchiveError("Password-protected archives are not supported")
        raise ArchiveError(f"{Path(args[0]).name} failed ({result.returncode}): {output[-800:]}")
    return output


def _list_with_7z(tool: str, archive: Path) -> list[tuple[str, int]]:
    # -p with a dummy password makes encrypted archives fail instead of prompting.
    output = _run([tool, "l", "-slt", "-sccUTF-8", "-p-", str(archive)])
    _, _, body = output.replace("\r\n", "\n").partition("\n----------\n")
    entries: list[tuple[str, int]] = []
    for block in body.split("\n\n"):
        fields = dict(line.split(" = ", 1) for line in block.splitlines() if " = " in line)
        if "Path" in fields:
            is_dir = fields.get("Folder") == "+" or fields.get("Attributes", "").startswith("D")
            name = fields["Path"] + ("/" if is_dir else "")
            entries.append((name, int(fields.get("Size") or 0)))
    return entries


def list_archive(archive: Path) -> list[tuple[str, int]]:
    """Return [(entry name, uncompressed size)] without extracting."""
    archive = Path(archive)
    suffix = archive.suffix.lower()
    if suffix not in SUPPORTED:
        raise ArchiveError(f"Unsupported archive type: {suffix}")
    if suffix == ".zip":
        with zipfile.ZipFile(archive) as zf:
            return [(info.filename, info.file_size) for info in zf.infolist()]
    if suffix == ".7z":
        try:
            import py7zr
            with py7zr.SevenZipFile(archive) as sz:
                return [(f.filename + ("/" if f.is_directory else ""), f.uncompressed or 0) for f in sz.list()]
        except ImportError:
            pass
    tool = find_tool("7z", "7zz", "7za")
    if tool:
        return _list_with_7z(tool, archive)
    unrar = find_tool("unrar", "UnRAR")
    if suffix == ".rar" and unrar:
        names = _run([unrar, "lb", "-p-", str(archive)]).splitlines()
        return [(name, 0) for name in names if name.strip()]
    raise ArchiveError("Cannot read this archive. Install 7-Zip (https://www.7-zip.org) or UnRAR.")


def _extract_zip(archive: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            if info.flag_bits & 0x1:
                raise ArchiveError("Password-protected archives are not supported")
            if stat.S_ISLNK(info.external_attr >> 16):
                continue  # never materialise links from an untrusted archive
            zf.extract(info, destination)


def _extract_external(archive: Path, destination: Path) -> None:
    suffix = archive.suffix.lower()
    if suffix == ".7z":
        try:
            import py7zr
            with py7zr.SevenZipFile(archive) as sz:
                if sz.needs_password():
                    raise ArchiveError("Password-protected archives are not supported")
                sz.extractall(destination)
            return
        except ImportError:
            pass
    tool = find_tool("7z", "7zz", "7za")
    if tool:
        _run([tool, "x", "-y", "-p-", f"-o{destination}", str(archive)])
        return
    unrar = find_tool("unrar", "UnRAR")
    if suffix == ".rar" and unrar:
        _run([unrar, "x", "-y", "-p-", str(archive), str(destination) + os.sep])
        return
    try:
        import patoolib
        patoolib.extract_archive(str(archive), outdir=str(destination), interactive=False, verbosity=-1)
    except ImportError as exc:
        raise ArchiveError("No extractor found. Install 7-Zip or `pip install patool`.") from exc
    except Exception as exc:  # patool raises its own PatoolError
        raise ArchiveError(f"patool could not extract the archive: {exc}") from exc


def extract_archive(archive: Path, destination: Path) -> list[str]:
    """Extract into an empty or new directory and return the relative file paths."""
    archive, destination = Path(archive).resolve(), Path(destination).resolve()
    if not archive.is_file():
        raise ArchiveError(f"Archive not found: {archive}")
    if destination.exists() and any(destination.iterdir()):
        raise ArchiveError(f"Destination is not empty: {destination}")

    try:
        entries = list_archive(archive)
    except zipfile.BadZipFile as exc:
        raise ArchiveError(f"Corrupt zip file: {exc}") from exc
    for name, _ in entries:
        _check_name(name)
    _check_limits(len(entries), sum(size for _, size in entries))

    destination.parent.mkdir(parents=True, exist_ok=True)
    # Extract into a staging folder so a failure never leaves a partial result.
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".extract-") as tmp:
        staging = Path(tmp) / "content"
        staging.mkdir()
        try:
            (_extract_zip if archive.suffix.lower() == ".zip" else _extract_external)(archive, staging)
        except ArchiveError:
            raise
        except Exception as exc:
            raise ArchiveError(f"Extraction failed: {exc}") from exc
        for current, dirs, files in os.walk(staging):
            for name in dirs + files:
                item = Path(current) / name
                if item.is_symlink():
                    item.unlink()
        if destination.exists():
            destination.rmdir()
        staging.rename(destination)

    return sorted(p.relative_to(destination).as_posix() for p in destination.rglob("*") if p.is_file())


def read_entry(archive: Path, entry: str, limit: int = 1_000_000) -> str:
    """Return one text file from an archive without leaving anything on disk."""
    _check_name(entry)
    sizes = dict(list_archive(archive))
    if entry not in sizes or entry.endswith("/"):
        raise ArchiveError(f"No such file in archive: {entry}")
    if sizes[entry] > limit:
        raise ArchiveError(f"{entry} is too large to read directly ({sizes[entry]} bytes)")
    if Path(archive).suffix.lower() == ".zip":
        with zipfile.ZipFile(archive) as zf:
            if zf.getinfo(entry).flag_bits & 0x1:
                raise ArchiveError("Password-protected archives are not supported")
            data = zf.read(entry)
    else:
        with tempfile.TemporaryDirectory(prefix="acode-peek-") as tmp:
            out = Path(tmp) / "x"
            extract_archive(archive, out)
            data = (out / entry).read_bytes()
    if b"\x00" in data[:8192]:
        raise ArchiveError(f"{entry} is a binary file")
    return data.decode("utf-8", errors="replace")


def create_archive(source: Path, output: Path) -> Path:
    """Pack the contents of `source` (not the folder itself) into `output`."""
    source, output = Path(source).resolve(), Path(output).resolve()
    suffix = output.suffix.lower()
    if suffix not in SUPPORTED:
        raise ArchiveError(f"Unsupported archive type: {suffix}")
    if not source.is_dir():
        raise ArchiveError(f"Source folder not found: {source}")
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="acode-pack-") as tmp:
        built = Path(tmp) / f"out{suffix}"
        files = [p for p in sorted(source.rglob("*"))
                 if not p.is_symlink() and p.resolve() != output]
        if suffix == ".zip":
            with zipfile.ZipFile(built, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as zf:
                for path in files:
                    if path.is_file() or not any(path.iterdir()):
                        zf.write(path, path.relative_to(source).as_posix())
        elif suffix == ".7z":
            try:
                import py7zr
                with py7zr.SevenZipFile(built, "w") as sz:
                    for path in files:
                        if path.is_file():
                            sz.write(path, path.relative_to(source).as_posix())
            except ImportError:
                tool = find_tool("7z", "7zz", "7za")
                if not tool:
                    raise ArchiveError("Creating .7z needs py7zr or 7-Zip") from None
                _run([tool, "a", "-y", str(built), "."], cwd=source)
        else:
            tool = find_tool("rar", "Rar")
            if not tool:
                raise ArchiveError("Creating .rar needs WinRAR's rar.exe. Use .zip or .7z instead.")
            _run([tool, "a", "-r", "-y", str(built), "."], cwd=source)
        shutil.move(str(built), str(output))
    return output
