#!/usr/bin/env python3
"""Serve MIDI Organ Studio on loopback, optionally loading a local ERM library."""
import argparse
import base64
import json
import re
import sys
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent
APP = ROOT / 'Eminent_Organ_Studio_v052.html'
DEFAULT = Path.home() / 'Library/Application Support/MIDI Organ Studio/ERM Library' if sys.platform == 'darwin' else Path.home() / '.midi-organ-studio/ERM Library'
BANK = re.compile(r'(<script id="libraryData" type="application/json">)(.*?)(</script>)', re.S)


def entries(source):
    if source.is_dir():
        for path in sorted(source.rglob('*')):
            if path.is_file() and not path.is_symlink() and path.suffix.lower() == '.erm' and path.stat().st_size == 8204:
                yield path.relative_to(source).as_posix(), path.read_bytes()
    else:
        with zipfile.ZipFile(source) as z:
            for item in z.infolist():
                if not item.is_dir() and item.filename.lower().endswith('.erm') and item.file_size == 8204:
                    yield item.filename.replace('\\', '/'), z.read(item)


def load_bank(source):
    if source is None:
        return []
    bank = []
    seen = set()
    for name, raw in entries(source):
        parts = PurePosixPath(name).parts
        if not parts or '..' in parts or name.startswith('/') or len(raw) != 8204:
            continue
        # Harmonic values are 32-bit little-endian integers from 0 to 255.
        if any(raw[4 + i:8196:4].count(0) != 2048 for i in (1, 2, 3)):
            continue
        # Original download may wrap its collections in a Register directory.
        if len(parts) > 2 and parts[0].lower() in ('register', 'registers'):
            parts = parts[1:]
        if len(parts) == 1:
            parts = ('Local',) + parts
        name = '/'.join(parts)
        if name in seen:
            continue
        seen.add(name)
        bank.append(dict(path=name, group=parts[0], data=base64.b64encode(raw).decode('ascii')))
    return bank


def render_app(bank):
    source = APP.read_text(encoding='utf-8')
    payload = json.dumps(bank, ensure_ascii=True, separators=(',', ':')).replace('<', '\\u003c')
    if len(list(BANK.finditer(source))) != 1:
        raise ValueError('Expected exactly one library placeholder')
    return BANK.sub(lambda m: m[1] + payload + m[3], source, count=1).encode('utf-8')


def serve(page, port, open_browser):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.split('?', 1)[0] not in ('/', '/Eminent_Organ_Studio_v052.html'):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(page)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(page)
    with ThreadingHTTPServer(('127.0.0.1', port), Handler) as server:
        url = 'http://127.0.0.1:%d/' % server.server_port
        print('MIDI Organ Studio: ' + url, flush=True)
        print('Use a Web MIDI-capable browser (Chromium/Chrome or Firefox). Ctrl+C stops the server.', flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--library', type=Path, help='Official Register ZIP or extracted ERM directory')
    p.add_argument('--port', type=int, default=8765, help='Loopback port; use 0 for an available port')
    p.add_argument('--no-browser', action='store_true')
    args = p.parse_args()
    source = args.library or (DEFAULT if DEFAULT.is_dir() else None)
    if source is not None:
        source = source.expanduser()
        if not source.exists():
            p.error('ERM library does not exist: ' + str(source))
    try:
        bank = load_bank(source)
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        p.error('Could not read the ERM library: ' + str(exc))
    print('%d local ERM voices loaded. No voice files are uploaded.' % len(bank), flush=True)
    try:
        serve(render_app(bank), args.port, not args.no_browser)
    except OSError as exc:
        p.error(str(exc) + '; try --port 0 if the default port is busy')


if __name__ == '__main__':
    main()
