import hashlib
import io
import json
import random
import shutil
import struct
import subprocess
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import flac_converter
import organ_downloads
from flac_converter import MANIFEST, Converter
from organ_downloads import Downloads
from tools.convert_flac import wav_info


def chunk(tag, data):
    return tag + struct.pack('<I', len(data)) + data + b'\0' * (len(data) & 1)


def wav(bits=16, channels=2, frames=500, fmt=1, loop=None, cues=(), seed=1):
    step = bits // 8 * channels
    pcm = random.Random(seed).getrandbits(frames * step * 8).to_bytes(frames * step, 'little')
    body = chunk(b'fmt ', struct.pack('<HHIIHH', fmt, channels, 1000, 1000 * step, step, bits))
    if cues:
        body += chunk(b'cue ', struct.pack('<I', len(cues)) + b''.join(struct.pack('<II4sIII', i, c, b'data', 0, 0, c) for i, c in enumerate(cues)))
    if loop:
        body += chunk(b'smpl', bytes(28) + struct.pack('<II', 1, 0) + struct.pack('<6I', 0, 0, *loop, 0, 0))
    body += chunk(b'data', pcm)
    return b'RIFF' + struct.pack('<I', len(body) + 4) + b'WAVE' + body, pcm


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / 'out'
        downloads = Downloads(self.root / 'settings.json')
        downloads.set_folder('flac', str(self.out))
        self.converter = Converter(downloads, self.root / 'ffmpeg')
        self.src = self.root / 'Organ'
        (self.src / 'Flute').mkdir(parents=True)

    def wait(self, key):
        for _ in range(3000):
            if not self.converter.jobs[key]['active']:
                return self.converter.jobs[key]
            time.sleep(.01)
        self.fail('still running')


@unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg is not installed')
class ConvertTests(Base):
    def decode(self, path, codec):
        return subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-f', codec[4:], '-c:a', codec, '-'],
                              check=True, capture_output=True).stdout

    def test_folder_becomes_a_lossless_copy(self):
        for bits, channels in ((8, 1), (16, 2), (24, 2)):
            data, pcm = wav(bits, channels, loop=(100, 399), cues=(50, 420))
            (self.src / 'Flute' / ('%d.WAV' % bits)).write_bytes(data)
        (self.src / 'A.organ').write_text('[Organ]')
        (self.src / '.DS_Store').write_text('x')
        before = {p: p.read_bytes() for p in self.src.rglob('*') if p.is_file()}
        job = self.wait(self.converter.start_folder(self.src))
        self.assertEqual((job['message'], job['converted'], job['copied'], job['kept']), ('Ready', 3, 1, []))
        copy = self.out / 'Organ FLAC'
        self.assertEqual(sorted(p.relative_to(copy).as_posix() for p in copy.rglob('*') if p.is_file()),
                         ['A.organ', 'Flute/16.flac', 'Flute/24.flac', 'Flute/8.flac', MANIFEST])
        for bits, channels in ((8, 1), (16, 2), (24, 2)):
            codec = 'pcm_u8' if bits == 8 else 'pcm_s%dle' % bits
            self.assertEqual(self.decode(copy / 'Flute' / ('%d.flac' % bits), codec), wav(bits, channels)[1])
        marks = json.loads((copy / MANIFEST).read_text())['loops']
        self.assertEqual(marks['Flute/24.flac'], {'start': .1, 'end': .4, 'release': .42})
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        again = self.wait(self.converter.start_folder(self.src))
        self.assertEqual(Path(again['path']).name, 'Organ FLAC 2')

    def test_recordings_flac_cannot_hold_stay_wav(self):
        files = {'float.wav': wav(32, fmt=3)[0], 'deep.wav': wav(32)[0], 'broken.wav': b'nonsense', 'same.wav': wav()[0]}
        for name, data in files.items():
            (self.src / name).write_bytes(data)
        (self.src / 'same.flac').write_bytes(b'other')
        job = self.wait(self.converter.start_folder(self.src))
        self.assertEqual((job['converted'], len(job['kept'])), (0, 4))
        for name, data in files.items():
            self.assertEqual((self.out / 'Organ FLAC' / name).read_bytes(), data)
        self.assertEqual((self.out / 'Organ FLAC' / 'same.flac').read_bytes(), b'other')

    def test_files_sent_by_the_browser(self):
        self.converter.find()
        key = self.converter.begin('Organ', 3)
        earlier = json.dumps({'format': 'Eminent FLAC loops v1', 'loops': {'old.flac': {'start': 1, 'end': 2}}}).encode()
        for name, data in ((MANIFEST, earlier), ('x/A.organ', b'[Organ]'), ('x/a.wav', wav(loop=(100, 399))[0])):
            self.converter.receive(key, name, io.BytesIO(data), len(data))
        self.converter.finish(key)
        copy = self.out / 'Organ FLAC'
        self.assertEqual(sorted(json.loads((copy / MANIFEST).read_text())['loops']), ['old.flac', 'x/a.flac'])
        self.assertEqual((copy / 'x/A.organ').read_bytes(), b'[Organ]')
        self.assertEqual([p.name for p in self.out.iterdir()], ['Organ FLAC'])

    def test_problems_leave_nothing_behind(self):
        self.converter.find()
        key = self.converter.begin('Organ', 2)
        self.converter.receive(key, 'a.organ', io.BytesIO(b'x'), 1)
        for name in ('../a.wav', '/a.wav', 'x//a', ''):
            with self.assertRaises(ValueError):
                self.converter.receive(key, name, io.BytesIO(b'x'), 1)
        with self.assertRaises(ValueError):
            self.converter.finish(key)  # One file has not arrived.
        cancelled = self.converter.begin('Organ', 2)
        self.converter.cancel(cancelled)
        with self.assertRaises(ValueError):
            self.converter.receive(cancelled, 'a.wav', io.BytesIO(b'x'), 1)
        short = self.converter.begin('Organ', 1)
        with self.assertRaises(OSError):
            self.converter.receive(short, 'a.wav', io.BytesIO(b'x'), 9)
        (self.src / 'notes.txt').write_text('x')
        self.assertIn('no WAV', self.wait(self.converter.start_folder(self.src))['message'])
        self.assertEqual(list(self.out.iterdir()), [])
        for name in ('', '..', 'a/b'):
            with self.assertRaises(ValueError):
                self.converter.begin(name)

    def test_output_inside_the_source_is_refused(self):
        with self.assertRaises(ValueError):
            self.converter.start_folder(self.root)


class InstallTests(Base):
    def install(self, data, digest=None, runs=True):
        entry = ('a.whl', digest or hashlib.sha256(data).hexdigest())

        def fetch(url, part, job, check):
            part.write_bytes(data)
        with mock.patch.object(organ_downloads, 'fetch', fetch), \
                mock.patch.dict(flac_converter.FFMPEG, {(flac_converter.sys.platform, 'x86_64'): entry}), \
                mock.patch.object(flac_converter.platform, 'machine', return_value='AMD64'), \
                mock.patch.object(flac_converter.shutil, 'which', return_value=None), \
                mock.patch.object(flac_converter, 'PLACES', ()), \
                mock.patch.object(flac_converter, 'works', lambda p: runs and Path(p).is_file()):
            return self.converter.get_ffmpeg()

    def wheel(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as z:
            z.writestr('imageio_ffmpeg/binaries/README.md', 'x')
            z.writestr('imageio_ffmpeg/binaries/ffmpeg-test', 'program')
        return data.getvalue()

    def test_installed_once(self):
        program = Path(self.install(self.wheel()))
        self.assertEqual(program.read_text(), 'program')
        self.assertEqual([p.name for p in program.parent.iterdir()], [program.name])
        self.assertEqual(self.converter.get_ffmpeg(), str(program))

    def test_damaged_or_unusable_download_is_refused(self):
        for options in (dict(digest='0' * 64), dict(runs=False)):
            with self.assertRaises(ValueError):
                self.install(self.wheel(), **options)
            self.assertFalse(self.converter.install['active'])
            self.assertIn('could not be installed', self.converter.install['message'])

    def test_release_marker(self):
        path = self.root / 'a.wav'
        path.write_bytes(wav(cues=(10, 450))[0])
        self.assertEqual(wav_info(path), {'release': .45})


if __name__ == '__main__':
    unittest.main()
