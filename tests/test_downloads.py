import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import launch
import organ_downloads
from organ_downloads import Downloads

ITEM = 'palo-burea'


def archive(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as z:
        for name, body in files.items():
            z.writestr(name, body)
    return data.getvalue()


class Response(io.BytesIO):
    def __init__(self, data, start=0, stop=None, ranges=True):
        super().__init__(data[start if ranges else 0:stop])
        self.status = 206 if start and ranges else 200
        self.headers = {'Content-Length': str(len(data) - (start if ranges else 0))}


class DownloadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.settings = self.root / 'settings.json'
        self.downloads = Downloads(self.settings)
        self.downloads.set_folder('sampled', str(self.root / 'My organs'))

    def fetch(self, open_url):
        with mock.patch.object(organ_downloads, 'open_url', open_url), mock.patch.object(time, 'sleep'):
            self.downloads.start(ITEM)
            for _ in range(1000):
                if not self.downloads.jobs[ITEM]['active']:
                    break
                threading.Event().wait(.01)
        return self.downloads.jobs[ITEM]['message']

    def test_folders_and_installed_items_survive_a_restart(self):
        self.downloads.set_folder('aeolus', str(self.root / 'Pipes'))
        self.assertEqual(self.fetch(lambda url, start: Response(archive({'A.organ': 'x'}))), 'Ready')
        again = Downloads(self.settings)
        self.assertEqual(again.folders['aeolus'], str(self.root / 'Pipes'))
        self.assertEqual(again.folders['sampled'], str(self.root / 'My organs'))
        self.assertEqual(again.folders['eminent'], str(organ_downloads.FOLDERS['eminent']))
        self.assertEqual([f['path'] for f in again.files(ITEM)], ['A.organ'])

    def test_dropped_transfer_is_resumed(self):
        data, starts = archive({'A.organ': 'x' * 5000}), []
        for ranges in (True, False):
            self.downloads.installed.clear()
            self.downloads.set_folder('sampled', str(self.root / str(ranges)))
            starts.clear()

            def open_url(url, start):
                starts.append(start)
                return Response(data, start, 2000 if len(starts) == 1 else None, ranges)
            self.assertEqual(self.fetch(open_url), 'Ready')
            self.assertEqual(starts, [0, 2000])
            self.assertEqual(self.downloads.file(ITEM, 'A.organ').read_text(), 'x' * 5000)

    def test_failures_leave_nothing_behind(self):
        def refused(url, start):
            raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)

        def offline(url, start):
            raise urllib.error.URLError('offline')
        for open_url, message in ((refused, '404 Not Found'), (offline, 'keeps closing'),
                                  (lambda url, start: Response(b'<html>'), 'valid archive'),
                                  (lambda url, start: Response(archive({'../out.txt': 'x'})), 'Unsafe path')):
            self.assertIn(message, self.fetch(open_url))
            self.assertIsNone(self.downloads.path(ITEM))
            self.assertEqual(list((self.root / 'My organs').iterdir()), [])
        self.assertFalse((self.root / 'out.txt').exists())

    def test_only_listed_items_and_full_paths(self):
        with self.assertRaises(ValueError):
            self.downloads.start('https://example.com/a.zip')
        for kind, path in (('other', str(self.root)), ('sampled', 'relative'), ('sampled', '')):
            with self.assertRaises(ValueError):
                self.downloads.set_folder(kind, path)
        for item in organ_downloads.CATALOG:
            self.assertTrue(item['url'].startswith('https://') and item['licence'])

    def test_redirects_stay_on_the_site(self):
        follow = organ_downloads.SameHostRedirect().redirect_request
        request = urllib.request.Request('https://www.example.com/a.zip')
        self.assertEqual(follow(request, None, 302, '', {}, 'https://example.com/b.zip').full_url, 'https://example.com/b.zip')
        for url in ('http://www.example.com/b.zip', 'https://example.org/b.zip', 'file:///etc/passwd'):
            with self.assertRaises(ValueError):
                follow(request, None, 302, '', {}, url)

    def test_old_archive_names(self):
        item = zipfile.ZipInfo('Pite\u00e5.wav'.encode('utf-8').decode('cp437'))
        self.assertEqual(organ_downloads.entry_name(item), 'Pite\u00e5.wav')
        item = zipfile.ZipInfo('Pite\u00e5.wav'.encode('cp1252').decode('cp437'))
        self.assertEqual(organ_downloads.entry_name(item), 'Pite\u00e5.wav')


class LauncherTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.studio = launch.Studio([], self.root / 'settings.json')
        organ = self.root / 'organ'
        organ.mkdir()
        (organ / 'A #1.wav').write_bytes(b'sound')
        (self.root / 'secret.txt').write_text('no')
        self.studio.downloads.installed[ITEM] = str(organ)
        server = ThreadingHTTPServer(('127.0.0.1', 0), launch.make_handler(self.studio))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.url = 'http://127.0.0.1:%d' % server.server_port

    def get(self, path, data=None, **headers):
        body = None if data is None else json.dumps(data).encode()
        request = urllib.request.Request(self.url + path, body, {k.replace('_', '-'): v for k, v in headers.items()})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    def test_requests_need_the_page_token(self):
        token = self.studio.token
        self.assertIn(token.encode(), self.get('/')[1])
        self.assertEqual(self.get('/', Host='evil.example')[0], 403)
        for path in ('/api/state', '/files/%s/A%%20%%231.wav' % ITEM):
            self.assertEqual(self.get(path)[0], 403)
            self.assertEqual(self.get(path, X_Organ_Token='wrong')[0], 403)
            self.assertEqual(self.get(path, X_Organ_Token=token, Host='evil.example')[0], 403)
            self.assertEqual(self.get(path, X_Organ_Token=token)[0], 200)
        self.assertEqual(self.get('/api/folder', {'type': 'sampled', 'path': str(self.root)})[0], 403)

    def open(self, kind, chosen):
        starts = []

        def dialog(start, prompt, midi):
            starts.append((start, midi))
            if isinstance(chosen, Exception):
                raise chosen
            return chosen and str(chosen)
        with mock.patch.object(organ_downloads, 'pick_folder', dialog):
            status, body = self.get('/api/open', {'type': kind}, X_Organ_Token=self.studio.token)
        return status, json.loads(body), starts[0] if starts else None

    def test_each_kind_remembers_its_main_folder(self):
        for kind in ('sampled', 'eminent', 'aeolus'):
            organ = self.root / kind / 'One organ'
            organ.mkdir(parents=True)
            (organ / 'a.txt').write_text(kind)
            status, found, _ = self.open(kind, organ)
            self.assertEqual((status, found['name'], [f['path'] for f in found['files']]), (200, 'One organ', ['a.txt']))
            self.assertEqual(self.get('/files/%s/a.txt' % found['id'], X_Organ_Token=self.studio.token)[1], kind.encode())
        songs = self.root / 'songs'
        songs.mkdir()
        (songs / 'a.mid').write_bytes(b'MThd')
        (songs / 'private.txt').write_text('no')
        found = self.open('midi', songs / 'a.mid')[1]
        self.assertEqual(found['files'], [{'path': 'a.mid', 'size': 4}])
        for name, status in (('a.mid', 200), ('private.txt', 404)):
            self.assertEqual(self.get('/files/%s/%s' % (found['id'], name), X_Organ_Token=self.studio.token)[0], status)
        self.studio.downloads.__init__(self.root / 'settings.json')  # As after a restart.
        for kind in ('sampled', 'eminent', 'aeolus'):
            self.assertEqual(self.open(kind, None)[1:], ({'cancelled': True}, (self.root / kind, False)))
        self.assertEqual(self.open('midi', None)[2], (songs, True))

    def test_open_without_a_dialog_or_folder(self):
        self.assertEqual(self.open('sampled', OSError('none'))[1], {'dialog': False})
        self.assertEqual(self.open('other', None)[0], 400)
        self.studio.downloads.main_folders['aeolus'] = str(self.root / 'unplugged' / 'Aeolus')
        self.assertEqual(self.open('aeolus', None)[2], (self.root, False))
        self.assertEqual(self.get('/api/open', {'type': 'midi'})[0], 403)

    def test_files_stay_inside_the_organ_folder(self):
        token = self.studio.token
        self.assertEqual(self.get('/files/%s/A%%20%%231.wav' % ITEM, X_Organ_Token=token)[1], b'sound')
        for name in ('../secret.txt', '%2e%2e/secret.txt', '/etc/passwd', ''):
            self.assertEqual(self.get('/files/%s/%s' % (ITEM, name), X_Organ_Token=token)[0], 404)


if __name__ == '__main__':
    unittest.main()
