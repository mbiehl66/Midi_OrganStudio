"""Convert folders of WAV recordings to FLAC and back with ffmpeg, which is downloaded when first needed."""
import filecmp
import hashlib
import itertools
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import organ_downloads
from tools.convert_flac import MANIFEST, OLD_MANIFEST

# ffmpeg.org publishes source code only. These are the ready-made programs of the imageio-ffmpeg project on the
# Python package index: one fixed version, and the checksum of each file.
WHEELS = 'https://files.pythonhosted.org/packages/'
FFMPEG = {
    ('darwin', 'arm64'): ('dc/4d/6dd3d55215c69761ffcdd5042ac761cc8b70f2777f363e0e7850336523d0/imageio_ffmpeg-0.8.2-py3-none-macosx_12_0_arm64.whl',
                          '113f7c0b6ea4bbc67005ddb0d8b63ed27a35b01c13c79ea9c459442f627aa4f3'),
    ('darwin', 'x86_64'): ('9a/ba/3fec33193ac1ac28eb1a096d753955fa1db6cb09affc9eb935f3f6abbb2f/imageio_ffmpeg-0.8.2-py3-none-macosx_10_13_x86_64.whl',
                           'f9cbd6416cf0238f0e94167d91b3326b22d4588eeae1fd788c2e7cac9fc0c7c5'),
    ('win32', 'x86_64'): ('d9/07/73b19acba7237928a8199c5526d9370b842bf51db457c4cbe835d7d2b9cd/imageio_ffmpeg-0.8.2-py3-none-win_amd64.whl',
                          'c5d528e1daa9c17c71d7a600c31e1a0983ca739a20dd014159b2b7431b0b1ea7'),
    ('win32', 'arm64'): ('7f/d3/577da0f5ad1f7baec1e7c2052bf6a837de4799b634754a36374348da0184/imageio_ffmpeg-0.8.2-py3-none-win_arm64.whl',
                         'bfff5584740caa1e84375f53d3e7dc2dd12051d5c56e3bc3611c76c6e2300c76'),
    ('linux', 'x86_64'): ('5d/14/3b70aad546d18016d41ab45f41046ea0ab857a9b353fdf12f3f07a7a6f15/imageio_ffmpeg-0.8.2-py3-none-manylinux_2_28_x86_64.whl',
                          '4749aa8d7c46c0c194373e97d0dba0b8cee66cd1c4fcea84a91ac37d46f79dc1'),
    ('linux', 'arm64'): ('1f/bb/215ed2738b3bc7ecfd2021d6017fcecfdd596615ff2ee4316e04ddd34868/imageio_ffmpeg-0.8.2-py3-none-manylinux_2_28_aarch64.whl',
                         'adc2265a001ea60b92b11898c01e47a4d1f3ff8443d7d5992c8e907dbfe8da92'),
}
MACHINES = {'amd64': 'x86_64', 'x86_64': 'x86_64', 'arm64': 'arm64', 'aarch64': 'arm64'}
# A double-clicked launcher on a Mac does not search the Homebrew folders.
LEFTOVER = re.compile(r'\..+\.(wav|flac)\.converting(\.plain|\.back)?$', re.I)
PLACES = ('/opt/homebrew/bin/ffmpeg', '/usr/local/bin/ffmpeg')


def run(command):
    return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def works(program):
    try:
        return b'Encoder flac' in run([str(program), '-hide_banner', '-h', 'encoder=flac']).stdout
    except OSError:
        return False


class Keep(ValueError):
    """Why a file stays as it is."""


def chunks(path):
    """Split a WAV file into the pieces around its audio data, and say where the audio is: (pieces, offset, size, format)."""
    size = path.stat().st_size
    with path.open('rb') as f:
        pieces = [f.read(12)]
        if pieces[0][:4] == b'wvpk':
            raise Keep('it is already compressed (WavPack)')
        if len(pieces[0]) != 12 or pieces[0][:4] != b'RIFF' or pieces[0][8:] != b'WAVE':
            raise Keep('not a standard WAV file')
        fmt = audio = None
        while f.tell() < size:
            header = f.read(8)
            length = struct.unpack('<I', header[4:])[0] if len(header) == 8 else 0
            if header[:4] == b'data' and not audio and len(header) == 8:
                if not fmt:
                    raise Keep('not a standard WAV file')
                length = min(length, size - f.tell())
                audio = f.tell(), length - length % fmt[2]
                pieces.append(header)
                f.seek(sum(audio))
                continue
            if length > 1 << 23:
                raise Keep('it holds more than sound')
            pieces.append(header + f.read(length + (length & 1)))
            if header[:4] == b'fmt ' and length >= 16:
                kind, channels, rate, _, align = struct.unpack_from('<HHIIH', pieces[-1], 8)
                if kind == 0xfffe and length >= 26:
                    kind = struct.unpack_from('<H', pieces[-1], 32)[0]
                if kind != 1 or not channels or not rate or align not in (channels, channels * 2, channels * 3):
                    raise Keep('FLAC cannot hold this sample format without loss')
                fmt = channels, rate, align
    if not audio or not audio[1]:
        raise Keep('no audio data')
    return pieces, audio[0], audio[1], fmt


def flac_blocks(path):
    """The metadata blocks of a FLAC file as (type, content), and where its audio starts."""
    blocks = []
    with path.open('rb') as f:
        if f.read(4) != b'fLaC':
            raise Keep('not a standard FLAC file')
        while True:
            header = f.read(4)
            if len(header) < 4:
                raise Keep('not a standard FLAC file')
            blocks.append((header[0] & 127, f.read(int.from_bytes(header[1:], 'big'))))
            if header[0] & 128:
                break
        if blocks[0][0] != 0 or len(blocks[0][1]) < 34:
            raise Keep('not a standard FLAC file')
        return blocks, f.tell()


STREAMINFO, APPLICATION, TAGS, PICTURE = 0, 2, 4, 6
RAW = {1: 'u8', 2: 's16le', 3: 's24le'}


def encode(ffmpeg, source, dest):
    """Write a FLAC file that also holds every other byte of the WAV file, and prove that it turns back into the same file."""
    pieces, offset, left, (channels, rate, align) = chunks(source)
    plain = dest.with_name(dest.name + '.plain')
    try:
        command = [str(ffmpeg), '-v', 'error', '-y', '-f', RAW[align // channels], '-ar', str(rate), '-ac', str(channels), '-i', 'pipe:0',
                   '-map_metadata', '-1', '-c:a', 'flac', '-f', 'flac', 'file:' + str(plain)]
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors)
            with source.open('rb') as f:
                f.seek(offset)
                try:
                    while left:
                        part = f.read(min(left, 1 << 20))
                        if not part:
                            break
                        process.stdin.write(part)
                        left -= len(part)
                    process.stdin.close()
                except OSError:
                    pass  # ffmpeg stopped early, which its result shows.
            if process.wait():
                errors.seek(0)
                raise Keep('ffmpeg: ' + errors.read().decode('utf-8', 'replace').strip()[-200:])
        blocks, start = flac_blocks(plain)
        # The same form as "flac --keep-foreign-metadata", so that the flac program can restore the file too.
        extra = [(APPLICATION, b'riff' + piece) for piece in pieces]
        write_flac(dest, [blocks[0]] + extra + [b for b in blocks[1:] if b[0] == TAGS], plain, start)
    finally:
        remove(plain)
    back = dest.with_name(dest.name + '.back')
    try:
        decode(ffmpeg, dest, back)
        if not filecmp.cmp(str(back), str(source), shallow=False):
            raise Keep('FLAC cannot hold this recording without loss')
    finally:
        remove(back)


def write_flac(dest, blocks, audio, start):
    with dest.open('wb') as out, audio.open('rb') as f:
        out.write(b'fLaC')
        for i, (kind, content) in enumerate(blocks):
            out.write(bytes([kind | (128 if i == len(blocks) - 1 else 0)]) + len(content).to_bytes(3, 'big') + content)
        f.seek(start)
        shutil.copyfileobj(f, out, 1 << 20)


def marker_chunks(marks, rate):
    """Loop and release of a FLAC file made by an earlier version, which kept them in a list beside the files."""
    found = b''
    marks = marks if isinstance(marks, dict) else {}
    number = lambda key: marks[key] if isinstance(marks.get(key), (int, float)) and 0 <= marks[key] < 1e5 else None
    start, end, release = number('start'), number('end'), number('release')
    if start is not None and end is not None and end > start:
        body = struct.pack('<9I', 0, 0, 10 ** 9 // rate, 60, 0, 0, 0, 1, 0) + struct.pack('<6I', 0, 0, round(start * rate), round(end * rate) - 1, 0, 0)
        found += b'smpl' + struct.pack('<I', len(body)) + body
    if release is not None:
        at = round(release * rate)
        found += b'cue ' + struct.pack('<IIII4sIII', 28, 1, 1, at, b'data', 0, 0, at)
    return found


def decode(ffmpeg, source, dest, marks=None):
    """Turn a FLAC file into WAV: the original file if it holds one, otherwise a new WAV with the same sound."""
    blocks, _ = flac_blocks(source)
    info = blocks[0][1]
    packed = int.from_bytes(info[10:18], 'big')
    rate, channels, bits, total = packed >> 44, (packed >> 41 & 7) + 1, (packed >> 36 & 31) + 1, packed & (1 << 36) - 1
    pieces = [b[1][4:] for b in blocks if b[0] == APPLICATION and b[1][:4] == b'riff']
    cut = next((i + 1 for i, piece in enumerate(pieces) if piece[:4] == b'data' and len(piece) == 8), 0)
    for kind, content in blocks:
        if kind == PICTURE or kind == TAGS and tags(content):
            raise Keep('it has tags or a picture that a WAV file would lose')
    if bits not in (8, 16, 24) or not total or not any(info[18:34]):
        raise Keep('the result could not be checked')
    if cut:
        align = next((struct.unpack_from('<H', p, 20)[0] for p in pieces if p[:4] == b'fmt ' and len(p) >= 24), 0)
        width = align // channels
    else:
        width = bits // 8
        size = total * channels * width
        extra = marker_chunks(marks, rate)
        if size + len(extra) + 64 >= 1 << 32:
            raise Keep('it is too long for a WAV file')
        tail = b'\0' * (size & 1) + extra
        pieces = [b'RIFF' + struct.pack('<I', 36 + size + len(tail)) + b'WAVE',
                  b'fmt ' + struct.pack('<IHHIIHH', 16, 1, channels, rate, rate * channels * width, channels * width, bits),
                  b'data' + struct.pack('<I', size), tail]
        cut = 3
    if width not in RAW:
        raise Keep('not a standard FLAC file')
    digest = hashlib.md5()
    with dest.open('wb') as out, tempfile.TemporaryFile() as errors:
        out.write(b''.join(pieces[:cut]))
        process = subprocess.Popen([str(ffmpeg), '-nostdin', '-v', 'error', '-i', 'file:' + str(source), '-map', '0:a:0',
                                    '-c:a', 'pcm_' + RAW[width], '-f', RAW[width], 'pipe:1'],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors)
        try:
            for part in iter(lambda: process.stdout.read(3 << 18), b''):
                out.write(part)
                digest.update(signed(part, bits) if width == 1 else part)
        except BaseException:
            process.kill()
            raise
        finally:
            process.stdout.close()
            process.wait()
        out.write(b''.join(pieces[cut:]))
    # FLAC files carry a checksum of the sound they were made from.
    if process.returncode or digest.digest() != info[18:34]:
        raise Keep('the FLAC file is damaged')


SIGNED = bytes(i ^ 128 for i in range(256))


def signed(part, bits):
    """8-bit WAV counts from 0, FLAC from -128. ffmpeg stores 8-bit sound as 16-bit."""
    part = part.translate(SIGNED)
    if bits == 8:
        return part
    wide = bytearray(2 * len(part))
    wide[1::2] = part
    return bytes(wide)


def tags(content):
    """The tags of a FLAC file, apart from the name of the program that wrote it."""
    try:
        at = 4 + struct.unpack_from('<I', content)[0]
        count, at, found = struct.unpack_from('<I', content, at)[0], at + 4, []
        for _ in range(count):
            size = struct.unpack_from('<I', content, at)[0]
            found.append(content[at + 4:at + 4 + size])
            at += 4 + size
        return [t for t in found if not t.lower().startswith(b'encoder=')]
    except struct.error:
        return [content]


def renamed(name, to):
    """The same name with the other ending, also in capitals, so that converting back restores it."""
    stem, old = name.rsplit('.', 1)
    return stem + '.' + (to.upper() if old.isupper() else to)


def remove(path):
    try:
        path.unlink()
    except OSError:
        pass


def sound(name, kind):
    return name.lower().endswith('.' + kind) and not name.startswith('.')


class Converter:
    """Replaces WAV files by FLAC and back. An original is deleted only after its replacement is checked."""

    def __init__(self, home):
        self.home = Path(home)
        self.lock = threading.RLock()
        self.installing = threading.Lock()
        self.install = dict(active=False, received=0, total=0, message='')
        self.program = None
        self.jobs = {}
        self.ids = itertools.count(1)

    # ---- ffmpeg
    def find(self):
        if not self.program:
            own = self.home / ('ffmpeg.exe' if sys.platform == 'win32' else 'ffmpeg')
            self.program = next((str(p) for p in (own, shutil.which('ffmpeg'), *PLACES) if p and works(p)), None)
        return self.program

    def prepare(self):
        """Start the one-time installation if it is needed."""
        with self.lock:
            if self.install['active'] or self.find():
                return
            self.install = dict(active=True, received=0, total=0, message='Connecting…')
        threading.Thread(target=self.get_ffmpeg, daemon=True).start()

    def get_ffmpeg(self):
        """Return the program, after installing it if necessary."""
        with self.installing:
            if self.find():
                self.install['active'] = False
                return self.program
            self.install = job = dict(active=True, received=0, total=0, message='Connecting…')
            part, unpacked = self.home / 'ffmpeg.part', self.home / 'ffmpeg.new'
            try:
                entry = FFMPEG.get((sys.platform, MACHINES.get(platform.machine().lower())))
                if not entry:
                    raise ValueError('There is no ready-made ffmpeg for this computer. Install ffmpeg yourself, then try again.')
                self.home.mkdir(parents=True, exist_ok=True)
                organ_downloads.fetch(WHEELS + entry[0], part, job, lambda: None)
                job['message'] = 'Installing'
                digest = hashlib.sha256()
                with part.open('rb') as f:
                    for chunk in iter(lambda: f.read(1 << 20), b''):
                        digest.update(chunk)
                if digest.hexdigest() != entry[1]:
                    raise ValueError('The downloaded file is damaged. Try again.')
                with zipfile.ZipFile(part) as archive:
                    name = next(n for n in archive.namelist() if n.startswith('imageio_ffmpeg/binaries/ffmpeg-'))
                    with archive.open(name) as source, unpacked.open('wb') as out:
                        shutil.copyfileobj(source, out, 1 << 20)
                unpacked.chmod(0o755)
                unpacked.replace(self.home / ('ffmpeg.exe' if sys.platform == 'win32' else 'ffmpeg'))
                if not self.find():
                    raise ValueError('It does not run on this computer. Install ffmpeg yourself, then try again.')
                job['message'] = ''
                return self.program
            except Exception as exc:
                job['message'] = 'ffmpeg could not be installed: ' + str(exc)
                raise ValueError(job['message'])
            finally:
                for leftover in (part, unpacked):
                    try:
                        leftover.unlink()
                    except OSError:
                        pass
                job['active'] = False

    # ---- conversion
    def convert(self, to, source, dest, marks=None):
        if to == 'flac':
            encode(self.program, source, dest)
        elif to == 'wav':
            decode(self.program, source, dest, marks)
        else:
            raise ValueError('Unknown format.')

    def one(self, to, stream, length, marks, work):
        """Convert a file sent by the page, which replaces the original itself. Returns the new file, in the folder work."""
        if not self.program:
            raise ValueError('ffmpeg is not installed yet.')
        source, dest = Path(work) / 'source', Path(work) / 'result'
        with source.open('wb') as out:
            while length:
                part = stream.read(min(length, 1 << 20))
                if not part:
                    raise OSError('The browser stopped sending.')
                out.write(part)
                length -= len(part)
        self.convert(to, source, dest, json.loads(marks) if marks else None)
        return dest

    def state(self):
        with self.lock:
            shown = ('id', 'name', 'to', 'active', 'files', 'done', 'converted', 'kept', 'before', 'after', 'message')
            return {'ffmpeg': {**self.install, 'ready': bool(self.program)},
                    'jobs': [{k: job[k] for k in shown} for job in self.jobs.values()]}

    def choose(self, to):
        """Convert a folder picked in the system dialog."""
        if to not in ('flac', 'wav'):
            raise ValueError('Unknown format.')
        try:
            chosen = organ_downloads.pick_folder(Path.home(), 'Choose the folder to convert to ' + to.upper())
        except OSError as exc:
            raise ValueError('The folder dialog did not open. ' + str(exc))
        if chosen:
            self.start(to, Path(chosen))

    def start(self, to, folder):
        folder = folder.resolve()
        if not folder.is_dir() or folder == Path(folder.anchor) or folder == Path.home().resolve():
            raise ValueError('Choose the folder of one organ.')
        with self.lock:
            if any(job['active'] and (job['folder'] == folder or folder in job['folder'].parents or job['folder'] in folder.parents)
                   for job in self.jobs.values()):
                raise ValueError('This folder is being converted already.')
            key = str(next(self.ids))
            self.jobs[key] = dict(id=key, name=folder.name, to=to, folder=folder, active=True, files=0, done=0, converted=0, kept=[],
                                  before=0, after=0, message='Waiting for ffmpeg', stop=False)
        threading.Thread(target=self.run_job, args=(self.jobs[key],), daemon=True).start()
        return key

    def cancel(self, key):
        with self.lock:
            if str(key) in self.jobs:
                self.jobs[str(key)]['stop'] = True

    def run_job(self, job):
        try:
            self.get_ffmpeg()
            job['message'] = 'Converting'
            found, marks, old = [], {}, 'wav' if job['to'] == 'flac' else 'flac'

            def unreadable(exc):
                raise exc
            for directory, dirs, files in os.walk(str(job['folder']), onerror=unreadable):
                base = Path(directory)
                dirs[:] = [d for d in dirs if not (base / d).is_symlink()]
                for name in files:
                    path = base / name
                    if path.is_symlink() or not path.is_file():
                        continue
                    if LEFTOVER.match(name):  # From a launcher that was closed during a conversion.
                        remove(path)
                    elif name in (MANIFEST, OLD_MANIFEST):
                        marks.update(self.read_marks(path))
                    elif sound(name, old):
                        found.append(path)
            if not found:
                raise ValueError('There are no %s files in this folder.' % old.upper())
            job['files'] = len(found)
            with ThreadPoolExecutor(max_workers=os.cpu_count() or 1) as pool:
                list(pool.map(lambda path: self.replace(job, path, marks.get(path)), sorted(found)))
            job['message'] = 'Stopped. The other files are unchanged.' if job['stop'] else 'Ready'
        except Exception as exc:
            job['message'] = str(exc)
        finally:
            job['active'] = False

    @staticmethod
    def read_marks(path):
        try:
            loops = json.loads(path.read_text(encoding='utf-8')).get('loops')
            return {path.parent / name: value for name, value in loops.items()}
        except (OSError, ValueError, AttributeError):
            return {}

    def replace(self, job, source, marks):
        """Put the converted file in the place of the original, which is deleted last."""
        if job['stop']:
            return
        target, work = source.with_name(renamed(source.name, job['to'])), source.with_name('.' + source.name + '.converting')
        reason, before, after = None, 0, 0
        try:
            try:
                if target.exists() and target.stat().st_size:
                    raise Keep('there is already a file named ' + target.name)
                info = source.stat()
                self.convert(job['to'], source, work, marks)
                with work.open('rb+') as f:
                    os.fsync(f.fileno())
                shutil.copystat(str(source), str(work))
                before, after = info.st_size, work.stat().st_size
                work.replace(target)
                source.unlink()
            finally:
                remove(work)
        except Exception as exc:
            reason = str(exc)
        with self.lock:
            job['done'] += 1
            if reason:
                job['kept'].append(source.relative_to(job['folder']).as_posix() + ': ' + reason)
            else:
                job['converted'] += 1
                job['before'] += before
                job['after'] += after
