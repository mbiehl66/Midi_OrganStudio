#!/usr/bin/env python3
"""Serve MIDI Organ Studio on loopback, optionally loading a local ERM library."""
import argparse
import base64
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, unquote, urlsplit

from browser_choice import open_app
from flac_converter import Converter, Keep
from organ_downloads import Downloads

ROOT = Path(__file__).resolve().parent
APP = ROOT / 'MIDI_Organ_Studio_v052.html'
DEFAULT = Path.home() / 'Library/Application Support/MIDI Organ Studio/ERM Library' if sys.platform == 'darwin' else Path.home() / '.midi-organ-studio/ERM Library'
SETTINGS = DEFAULT.parent / 'settings.json'
TOKEN_MARK = '__ORGAN_DOWNLOAD_TOKEN__'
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


def render_app(bank, token=''):
    source = APP.read_text(encoding='utf-8')
    payload = json.dumps(bank, ensure_ascii=True, separators=(',', ':')).replace('<', '\\u003c')
    if len(list(BANK.finditer(source))) != 1:
        raise ValueError('Expected exactly one library placeholder')
    source = source.replace(TOKEN_MARK, token)
    return BANK.sub(lambda m: m[1] + payload + m[3], source, count=1).encode('utf-8')


class Studio:
    """The current page, plus the downloads it can ask for."""

    def __init__(self, bank, settings=SETTINGS):
        self.token = secrets.token_urlsafe(24)
        self.page = render_app(bank, self.token)
        self.downloads = Downloads(settings, self.installed)
        self.converter = Converter(Path(settings).parent / 'ffmpeg')

    def state(self):
        return {**self.downloads.state(), 'flac': self.converter.state()}

    def installed(self, item, path):
        if item['type'] == 'eminent':
            self.page = render_app(load_bank(path), self.token)


def make_handler(studio):
    downloads, converter = studio.downloads, studio.converter

    class Handler(BaseHTTPRequestHandler):
        def allowed(self, api):
            # The Host check stops other sites reaching this server through DNS; the token stops other local pages.
            host = self.headers.get('Host', '')
            ok = host in ('%s:%d' % (h, self.server.server_port) for h in ('127.0.0.1', 'localhost'))
            if ok and api:
                ok = secrets.compare_digest(self.headers.get('X-Organ-Token', '').encode(), studio.token.encode())
            if not ok:
                self.send_error(403)
            return ok

        def start(self, status, kind, length):
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(length))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()

        def send(self, body, kind='text/html; charset=utf-8', status=200):
            self.start(status, kind, len(body))
            self.wfile.write(body)

        def send_json(self, data, status=200):
            self.send(json.dumps(data).encode('utf-8'), 'application/json', status)

        def send_file(self, path):
            with path.open('rb') as f:
                self.start(200, 'application/octet-stream', path.stat().st_size)
                shutil.copyfileobj(f, self.wfile, 1 << 20)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path in ('/', '/' + APP.name):
                if self.allowed(False):
                    self.send(studio.page)
                return
            if not url.path.startswith(('/api/', '/files/')):
                self.send_error(404)
                return
            if not self.allowed(True):
                return
            if url.path == '/api/state':
                self.send_json(studio.state())
            elif url.path == '/api/files':
                try:
                    self.send_json(downloads.files(parse_qs(url.query).get('id', [''])[0]))
                except (OSError, ValueError) as exc:
                    self.send_json({'error': str(exc)}, 400)
            elif url.path.startswith('/files/'):
                key, _, name = url.path[7:].partition('/')
                path = downloads.file(key, unquote(name))
                if path is None:
                    self.send_error(404)
                    return
                self.send_file(path)
            else:
                self.send_error(404)

        def do_POST(self):
            if not self.allowed(True):
                return
            try:
                length = int(self.headers.get('Content-Length') or 0)
                url = urlsplit(self.path)
                if url.path == '/api/flac/convert' and length >= 0:
                    query = {k: v[0] for k, v in parse_qs(url.query).items()}
                    with tempfile.TemporaryDirectory() as work:
                        try:
                            path = converter.one(query.get('to'), self.rfile, length, query.get('marks'), work)
                        except Keep as exc:
                            self.send_json({'keep': str(exc)}, 409)
                            return
                        self.send_file(path)
                    return
                if not 0 <= length <= 65536:
                    raise ValueError('Request too large.')
                data = json.loads(self.rfile.read(length) or b'{}')
                if not isinstance(data, dict):
                    raise ValueError('Invalid request.')
                key = str(data.get('id', ''))
                if self.path == '/api/open':
                    self.send_json(downloads.open(data.get('type')))
                    return
                action = {'/api/download': lambda: downloads.start(key),
                          '/api/cancel': lambda: downloads.cancel(key),
                          '/api/folder': lambda: downloads.set_folder(data.get('type'), data.get('path', '')),
                          '/api/choose': lambda: downloads.choose_folder(data.get('type')),
                          '/api/flac/prepare': converter.prepare,
                          '/api/flac/choose': lambda: converter.choose(data.get('to')),
                          '/api/flac/cancel': lambda: converter.cancel(key)}.get(self.path)
                if action is None:
                    self.send_error(404)
                    return
                action()
                self.send_json(studio.state())
            except (OSError, ValueError) as exc:
                self.send_json({'error': str(exc)}, 400)

        def handle(self):
            try:
                super().handle()
            except ConnectionError:
                pass  # The page was closed or a conversion cancelled.

        def log_message(self, *args):
            pass

    return Handler


def serve(studio, port, open_browser):
    Handler = make_handler(studio)
    with ThreadingHTTPServer(('127.0.0.1', port), Handler) as server:
        url = 'http://127.0.0.1:%d/' % server.server_port
        print('MIDI Organ Studio: ' + url, flush=True)
        print('Use a Web MIDI-capable browser (Chromium/Chrome or Firefox). Ctrl+C stops the server.', flush=True)
        print('Switch the organ or MIDI interface on before opening the browser. In Firefox, tick "Remember this decision" when it asks about MIDI.', flush=True)
        if open_browser:
            # In a thread, so that the app already answers while the window is open.
            threading.Thread(target=open_app, args=(url, SETTINGS.parent / 'browser.txt'), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--library', type=Path, help='Official Register ZIP or extracted ERM directory')
    p.add_argument('--port', type=int, default=8765, help='Loopback port; use 0 for an available port')
    p.add_argument('--no-browser', action='store_true', help='Start without asking for a browser or opening one')
    p.add_argument('--until-closed', action='store_true', help='Stop when the program that started this one ends')
    args = p.parse_args()
    if args.until_closed:
        threading.Thread(target=lambda: (sys.stdin.read(), os._exit(0)), daemon=True).start()
    source = args.library or Downloads(SETTINGS).path('eminent-register') or (DEFAULT if DEFAULT.is_dir() else None)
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
        serve(Studio(bank), args.port, not args.no_browser)
    except OSError as exc:
        p.error(str(exc) + '; try --port 0 if the default port is busy')


if __name__ == '__main__':
    main()
