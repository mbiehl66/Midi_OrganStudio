#!/usr/bin/env python3
"""Create a separate FLAC copy of an extracted organ, preserving forward loops."""
import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys


def wav_info(path):
    rate = None
    loop = None
    with path.open("rb") as f:
        head = f.read(12)
        if len(head) != 12 or head[:4] != b"RIFF" or head[8:] != b"WAVE":
            raise ValueError("not a standard RIFF WAVE file")
        while True:
            header = f.read(8)
            if not header:
                break
            if len(header) != 8:
                raise ValueError("truncated WAV")
            tag, size = struct.unpack("<4sI", header)
            pos = f.tell()
            if tag == b"fmt ":
                data = f.read(min(size, 40))
                if len(data) < 16:
                    raise ValueError("invalid WAV format")
                fmt, channels, rate = struct.unpack_from("<HHI", data)
                if fmt == 0xfffe and len(data) >= 40:
                    fmt = struct.unpack_from("<H", data, 24)[0]
                if fmt != 1 or not rate:
                    raise ValueError("only integer PCM WAV is converted")
            elif tag == b"smpl" and size >= 60:
                data = f.read(60)
                if len(data) == 60:
                    count = struct.unpack_from("<I", data, 28)[0]
                    kind, start, end = struct.unpack_from("<III", data, 40)
                    if count and kind == 0 and end >= start:
                        loop = (start, end + 1)
            f.seek(pos + size + (size & 1))
    if not rate:
        raise ValueError("missing WAV format")
    return {"start": loop[0] / rate, "end": loop[1] / rate} if loop else None


def convert(src, dst):
    src, dst = src.resolve(), dst.resolve()
    if not src.is_dir() or dst.exists() or src == dst or src in dst.parents:
        raise ValueError("choose an existing source and a new destination outside it")
    flac = shutil.which("flac")
    if not flac:
        raise ValueError("install the flac command-line tool first")
    if (src / "Eminent-FLAC-loops.json").exists():
        raise ValueError("source already contains a loop manifest")
    dst.mkdir(parents=True)
    loops = {}
    converted = retained = 0
    for directory, dirs, files in os.walk(src, followlinks=False):
        base = Path(directory)
        dirs[:] = [d for d in dirs if not (base / d).is_symlink()]
        out = dst / base.relative_to(src)
        out.mkdir(parents=True, exist_ok=True)
        existing = {name.lower() for name in files}
        for name in files:
            source, target = base / name, out / name
            if source.is_symlink() or not source.is_file():
                print("Skipped link or special file:", source)
                continue
            if source.suffix.lower() == ".wav":
                dest = target.with_suffix(".flac")
                if dest.name.lower() not in existing:
                    try:
                        loop = wav_info(source)
                        subprocess.run([flac, "--silent", "--verify",
                                        "--output-name=" + str(dest), str(source)], check=True)
                        if loop:
                            loops[dest.relative_to(dst).as_posix()] = loop
                        converted += 1
                        continue
                    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
                        if dest.exists():
                            dest.unlink()
                        print("Keeping WAV:", source, exc)
                retained += 1
            shutil.copy2(source, target)
    (dst / "Eminent-FLAC-loops.json").write_text(
        json.dumps({"format": "Eminent FLAC loops v1", "loops": loops}, indent=2),
        encoding="utf-8")
    return converted, retained


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        converted, retained = convert(args.source, args.destination)
        print(f"Finished. {converted} WAV files converted, {retained} retained.")
    except (ValueError, OSError) as exc:
        print("Conversion stopped:", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
