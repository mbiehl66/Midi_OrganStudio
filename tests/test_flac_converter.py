import hashlib
import io
import json
import os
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
        self.converter = Converter(self.root / 'ffmpeg')


@unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg is not installed')
class ConvertTests(Base):
    def setUp(self):
        super().setUp()
        self.organ = self.root / 'Organ'
        (self.organ / 'Flute').mkdir(parents=True)

    def run_job(self, to):
        job = self.converter.jobs[self.converter.start(to, self.organ)]
        for _ in range(3000):
            if not job['active']:
                return job
            time.sleep(.01)
        self.fail('still running')

    def files(self):
        return {p.relative_to(self.organ).as_posix(): p.read_bytes() for p in self.organ.rglob('*') if p.is_file()}

    def test_folder_is_replaced_and_restored_exactly(self):
        for bits, channels in ((8, 1), (16, 2), (24, 2)):
            (self.organ / 'Flute' / ('%d.wav' % bits)).write_bytes(wav(bits, channels, loop=(100, 399), cues=(50, 420))[0])
        plain = wav()[0]
        (self.organ / 'CAPITALS.WAV').write_bytes(plain)
        (self.organ / 'odd.wav').write_bytes(wav(8, 1, 501)[0] + chunk(b'LIST', b'INFOICMT' + b'a note'))
        (self.organ / 'junk.wav').write_bytes(plain + b'xyz')  # Bytes after the last chunk.
        (self.organ / 'short.wav').write_bytes(plain[:-7])  # Ends before its header says.
        (self.organ / 'A.organ').write_text('Pipe001=Flute\\16.wav')
        os.utime(str(self.organ / 'odd.wav'), (1e9, 1e9))
        before = self.files()
        job = self.run_job('flac')
        self.assertEqual((job['message'], job['converted'], job['kept']), ('Ready', 7, []))
        self.assertEqual(sorted(self.files()), ['A.organ', 'CAPITALS.FLAC', 'Flute/16.flac', 'Flute/24.flac', 'Flute/8.flac',
                                                'junk.flac', 'odd.flac', 'short.flac'])
        job = self.run_job('wav')
        self.assertEqual((job['message'], job['converted'], job['kept']), ('Ready', 7, []))
        self.assertEqual(self.files(), before)
        self.assertEqual((self.organ / 'odd.wav').stat().st_mtime, 1e9)

    @unittest.skipUnless(shutil.which('flac'), 'flac is not installed')
    def test_flac_program_restores_the_file_too(self):
        data = wav(24, 2, loop=(100, 399), cues=(50, 420))[0]
        (self.organ / 'a.wav').write_bytes(data)
        self.run_job('flac')
        subprocess.run(['flac', '-ds', '--keep-foreign-metadata', str(self.organ / 'a.flac')], check=True)
        self.assertEqual((self.organ / 'a.wav').read_bytes(), data)

    def test_files_that_cannot_be_converted_stay(self):
        files = {'float.wav': wav(32, fmt=3)[0], 'deep.wav': wav(32)[0], 'broken.wav': b'nonsense', 'empty.wav': wav(frames=0)[0],
                 'same.wav': wav()[0], 'same.flac': b'other'}
        for name, data in files.items():
            (self.organ / name).write_bytes(data)
        job = self.run_job('flac')
        self.assertEqual((job['converted'], len(job['kept'])), (0, 5))
        self.assertEqual(self.files(), files)

    def test_damaged_or_tagged_flac_stays(self):
        for name in ('good', 'damaged', 'tagged'):
            (self.organ / (name + '.wav')).write_bytes(wav(frames=20000)[0])
        self.run_job('flac')
        path = self.organ / 'damaged.flac'
        data = bytearray(path.read_bytes())
        data[len(data) // 2] ^= 255
        path.write_bytes(data)
        tagged = self.organ / 'tagged.flac'
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(tagged), '-metadata', 'title=x', '-c', 'copy', str(self.root / 't.flac')], check=True)
        shutil.copy(str(self.root / 't.flac'), str(tagged))
        job = self.run_job('wav')
        self.assertEqual(sorted(k.split(':')[0] for k in job['kept']), ['damaged.flac', 'tagged.flac'])
        self.assertEqual(sorted(self.files()), ['damaged.flac', 'good.wav', 'tagged.flac'])

    def test_flac_from_elsewhere_gets_its_listed_markers(self):
        data, pcm = wav()
        (self.organ / 'a.wav').write_bytes(data)
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(self.organ / 'a.wav'), str(self.organ / 'Flute/a.flac')], check=True)
        (self.organ / 'a.wav').unlink()
        (self.organ / MANIFEST).write_text(json.dumps({'loops': {'Flute/a.flac': {'start': .1, 'end': .4, 'release': .42}}}))
        self.assertEqual(self.run_job('wav')['converted'], 1)
        made = self.organ / 'Flute/a.wav'
        self.assertEqual(wav_info(made), {'start': .1, 'end': .4, 'release': .42})
        self.assertIn(pcm, made.read_bytes())

    def test_a_failed_check_keeps_the_original(self):
        data = wav()[0]
        (self.organ / 'a.wav').write_bytes(data)
        with mock.patch.object(flac_converter.filecmp, 'cmp', return_value=False):
            self.assertEqual(len(self.run_job('flac')['kept']), 1)
        self.assertEqual(self.files(), {'a.wav': data})

    def test_whole_disk_and_home_are_refused(self):
        for folder in (Path(self.organ.anchor), Path.home(), self.organ / 'missing'):
            with self.assertRaises(ValueError):
                self.converter.start('flac', folder)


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
