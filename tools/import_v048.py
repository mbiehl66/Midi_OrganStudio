#!/usr/bin/env python3
"""Stage Studio source from the v0.48 release without its bundled voice bank.

Review the generated files and test the app before committing them.
"""
import argparse
import json
from pathlib import Path, PurePosixPath
import re
import sys
import zipfile

BANK = re.compile(r'(<script\b[^>]*\bid=["\']libraryData["\'][^>]*>)(.*?)(</script>)', re.S | re.I)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.destination.exists():
        parser.error("destination must not already exist")
    entries = []
    with zipfile.ZipFile(args.archive) as archive:
        for item in archive.infolist():
            parts = PurePosixPath(item.filename).parts
            if item.is_dir() or not parts or parts[0] != "Eminent Organ Studio.app":
                continue
            relative = PurePosixPath(*parts[1:])
            if ".." in relative.parts or relative.is_absolute():
                raise ValueError("Unsafe archive path")
            name = str(relative)
            allowed = (
                name in {"Contents/Info.plist", "Contents/MacOS/OrganLauncher",
                         "Contents/Resources/server.pl", "Contents/Resources/convert_flac.py",
                         "Contents/Resources/Sampled organs.txt"}
                or re.fullmatch(r"Contents/Resources/Eminent_Organ_Studio_v048\.html", name)
            )
            if not allowed:
                continue
            data = archive.read(item)
            if name.endswith(".html"):
                html = data.decode("utf-8")
                matches = list(BANK.finditer(html))
                if len(matches) != 1:
                    raise ValueError("Expected one embedded voice library")
                bank = json.loads(matches[0].group(2))
                if not isinstance(bank, list):
                    raise ValueError("Unexpected voice library format")
                html = html[:matches[0].start(2)] + "[]" + html[matches[0].end(2):]
                data = html.encode("utf-8")
            entries.append((relative, data))
    if not any(str(p).endswith(".html") for p, _ in entries):
        raise ValueError("Release HTML not found")
    for relative, data in entries:
        target = args.destination / "Eminent Organ Studio.app" / str(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        if str(relative) == "Contents/MacOS/OrganLauncher":
            target.chmod(0o755)
    print("Source staged. Review files and test startup with local ERM voices before committing.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        sys.exit(f"Stopped: {exc}")
