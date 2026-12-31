#!/usr/bin/env python3
"""Inspect or import user-downloaded Eminent ERM files locally."""
import argparse
import hashlib
from pathlib import Path, PurePosixPath
import sys
import webbrowser
import zipfile

DOWNLOAD = "https://www.eminent-orgeln.de/upload/downloads/Register.zip"
DEFAULT = Path.home() / "Library/Application Support/MIDI Organ Studio/ERM Library"


def voices(source):
    if source.is_dir():
        for p in sorted(source.rglob("*")):
            if p.is_file() and not p.is_symlink() and p.suffix.lower() == ".erm":
                if p.stat().st_size == 8204:
                    yield p.name, p.read_bytes()
    else:
        with zipfile.ZipFile(source) as archive:
            for entry in archive.infolist():
                name = PurePosixPath(entry.filename.replace("\\", "/")).name
                if not entry.is_dir() and name.lower().endswith(".erm") and entry.file_size == 8204:
                    yield name, archive.read(entry)


def inventory(source):
    return {hashlib.sha256(data).hexdigest(): (name, data) for name, data in voices(source)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", nargs="?", type=Path, help="local ZIP or extracted folder")
    p.add_argument("--open", action="store_true", help="download the official Eminent library in the browser")
    p.add_argument("--compare", type=Path, help="compare another local ZIP or folder by file hash")
    p.add_argument("--install", action="store_true", help="copy voices to the local library")
    p.add_argument("--destination", type=Path, default=DEFAULT)
    args = p.parse_args()
    if args.open:
        webbrowser.open(DOWNLOAD)
    if args.source is None:
        if args.compare or args.install:
            p.error("a source is required")
        if not args.open:
            p.print_help()
        return
    items = inventory(args.source)
    print(f"{len(items)} distinct 8204-byte ERM files")
    if args.compare:
        other = inventory(args.compare)
        print(f"{len(items.keys() & other.keys())} matching, "
              f"{len(items.keys() - other.keys())} only in source, "
              f"{len(other.keys() - items.keys())} only in comparison")
    if args.install:
        dest = args.destination.expanduser()
        dest.mkdir(parents=True, exist_ok=True)
        installed = inventory(dest)
        added = 0
        for digest, (name, data) in items.items():
            if digest in installed:
                continue
            path = dest / name
            if path.exists() and path.read_bytes() != data:
                path = dest / (Path(name).stem + "-" + digest[:12] + ".erm")
            if not path.exists():
                with path.open("xb") as f:
                    f.write(data)
                added += 1
        print(f"{added} added to local library: {dest}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        sys.exit(f"Stopped: {exc}")
