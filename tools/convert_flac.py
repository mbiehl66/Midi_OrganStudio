#!/usr/bin/env python3
"""Create a separate FLAC copy of an extracted organ, preserving forward loops."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

MANIFEST = "Organ-Studio-FLAC-loops.json"
OLD_MANIFEST = "Eminent-FLAC-loops.json"  # Written by earlier versions; the app reads both.


def wav_info(path):
    """Loop and recorded release of a PCM WAV file in seconds, or None if it marks neither."""
    rate = None
    loop = None
    release = None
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
                data = f.read(min(size, 65536))
                if len(data) >= 60:
                    count = struct.unpack_from("<I", data, 28)[0]
                    for i in range(min(count, (len(data) - 36) // 24)):
                        kind, start, end = struct.unpack_from("<III", data, 40 + 24 * i)
                        if kind == 0 and end >= start:
                            loop = (start, end + 1)
                            break
                    else:
                        if count:
                            raise ValueError("no forward loop to preserve")
            elif tag == b"cue " and size >= 28:
                data = f.read(min(size, 65536))
                count = min(struct.unpack_from("<I", data)[0], (len(data) - 4) // 24)
                # The app starts the recorded release at the last marker.
                release = max((struct.unpack_from("<I", data, 24 + 24 * i)[0] for i in range(count)), default=None)
            f.seek(pos + size + (size & 1))
    if not rate:
        raise ValueError("missing WAV format")
    marks = {"start": loop[0] / rate, "end": loop[1] / rate} if loop else {}
    if release is not None:
        marks["release"] = release / rate
    return marks or None


def convert_file(flac, source, dest, copy):
    """Encode source to dest, or copy it unchanged if that fails.

    Returns (converted, loop).
    """
    try:
        loop = wav_info(source)
        result = subprocess.run(
            [flac, "--silent", "--verify", "--output-name=" + str(dest), str(source)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if result.returncode:
            detail = result.stderr.decode("utf-8", "replace").strip()
            raise ValueError(detail or f"flac exited with status {result.returncode}")
        return True, loop
    except (ValueError, OSError) as exc:
        dest.unlink(missing_ok=True)
        print("Keeping WAV:", source, exc)
    shutil.copy2(source, copy)
    return False, None


def raise_error(exc):
    raise exc


def convert(src, dst, jobs=None):
    src, dst = src.resolve(), dst.resolve()
    if not src.is_dir() or dst.exists() or src == dst or src in dst.parents:
        raise ValueError("choose an existing source and a new destination outside it")
    flac = shutil.which("flac")
    if not flac:
        raise ValueError("install the flac command-line tool first")
    if any((src / name).exists() for name in (MANIFEST, OLD_MANIFEST)):
        raise ValueError("source already contains a loop manifest")
    dst.mkdir(parents=True)
    # Each worker thread waits on its own flac process, so threads are enough.
    pool = ThreadPoolExecutor(max_workers=jobs or os.cpu_count() or 1)
    try:
        converted, retained = convert_tree(pool, flac, src, dst)
    except BaseException:
        # An incomplete copy must not be mistaken for a finished one.
        pool.shutdown(cancel_futures=True)
        shutil.rmtree(dst, ignore_errors=True)
        raise
    pool.shutdown()
    return converted, retained


def convert_tree(pool, flac, src, dst):
    pending = {}
    copies = []
    retained = 0
    # Without onerror, os.walk silently omits folders it cannot read.
    for directory, dirs, files in os.walk(src, onerror=raise_error, followlinks=False):
        base = Path(directory)
        for name in [d for d in dirs if (base / d).is_symlink()]:
            print("Skipped link or special file:", base / name)
            dirs.remove(name)
        out = dst / base.relative_to(src)
        out.mkdir(parents=True, exist_ok=True)
        taken = {name.lower() for name in files}
        for name in sorted(files):
            source, target = base / name, out / name
            if source.is_symlink() or not source.is_file():
                print("Skipped link or special file:", source)
                continue
            if source.suffix.lower() == ".wav":
                dest = target.with_suffix(".flac")
                if dest.name.lower() not in taken:
                    # Reserve the name so note.wav and note.WAV cannot share an output.
                    taken.add(dest.name.lower())
                    pending[pool.submit(convert_file, flac, source, dest, target)] = dest
                    continue
                print("Keeping WAV:", source, "another file already uses", dest.name)
                retained += 1
            copies.append(pool.submit(shutil.copy2, source, target))
    loops = {}
    converted = 0
    for done, future in enumerate(as_completed(pending), 1):
        encoded, loop = future.result()
        if encoded:
            converted += 1
            if loop:
                loops[pending[future].relative_to(dst).as_posix()] = loop
        else:
            retained += 1
        if done % 100 == 0:
            print(f"{done} of {len(pending)} WAV files processed", flush=True)
    for future in copies:
        future.result()
    (dst / MANIFEST).write_text(
        json.dumps({"format": "Eminent FLAC loops v1", "loops": dict(sorted(loops.items()))},
                   indent=2),
        encoding="utf-8")
    return converted, retained


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--jobs", type=int, help="files to encode at once (default: all CPU cores)")
    args = parser.parse_args()
    if args.jobs is not None and args.jobs < 1:
        parser.error("--jobs must be at least 1")
    try:
        converted, retained = convert(args.source, args.destination, args.jobs)
        print(f"Finished. {converted} WAV files converted, {retained} retained.")
    except (ValueError, OSError) as exc:
        print("Conversion stopped:", exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Conversion cancelled. The incomplete copy was removed.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
