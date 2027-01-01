"""Convert folders of WAV recordings to lossless FLAC copies with ffmpeg, which is downloaded when first needed."""
import hashlib
import itertools
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import organ_downloads
from organ_downloads import Cancelled
from tools.convert_flac import MANIFEST, OLD_MANIFEST, wav_info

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
PLACES = ('/opt/homebrew/bin/ffmpeg', '/usr/local/bin/ffmpeg')
JUNK = ('.ds_store', 'thumbs.db', 'desktop.ini')


def run(command):
    return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def works(program):
    try:
        return b'Encoder flac' in run([str(program), '-hide_banner', '-h', 'encoder=flac']).stdout
    except OSError:
        return False


def pcm_digest(path):
    """Bits per sample and MD5 of the audio data of a PCM WAV file, read without ffmpeg."""
    bits = align = 0
    with path.open('rb') as f:
        f.seek(12)
        while True:
            header = f.read(8)
            if len(header) < 8:
                raise ValueError('no audio data')
            tag, size = struct.unpack('<4sI', header)
            start = f.tell()
            if tag == b'fmt ':
                align, bits = struct.unpack_from('<HH', f.read(16), 12)
            elif tag == b'data':
                if not align or bits not in (8, 16, 24, 32):
                    raise ValueError('unsupported sample size')
                left = min(size, path.stat().st_size - start)
                left -= left % align
                digest = hashlib.md5()
                while left:
                    chunk = f.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    digest.update(chunk)
                    left -= len(chunk)
                return bits, digest.hexdigest()
            f.seek(start + size + (size & 1))


def encode(ffmpeg, source, dest):
    """Write dest and return the loop and release markers. Raises ValueError if the result is not identical."""
    marks = wav_info(source)
    bits, digest = pcm_digest(source)
    base = [str(ffmpeg), '-nostdin', '-v', 'error', '-y']
    result = run(base + ['-f', 'wav', '-i', 'file:' + str(source), '-map', '0:a:0', '-c:a', 'flac', '-f', 'flac', 'file:' + str(dest)])
    if result.returncode:
        raise ValueError(result.stderr.decode('utf-8', 'replace').strip()[-200:] or 'ffmpeg failed')
    codec = 'pcm_u8' if bits == 8 else 'pcm_s%dle' % bits
    result = run(base + ['-i', 'file:' + str(dest), '-map', '0:a:0', '-c:a', codec, '-f', 'md5', '-'])
    if result.returncode or result.stdout.decode('ascii', 'replace').strip() != 'MD5=' + digest:
        raise ValueError('FLAC cannot hold this recording without loss')
    return marks


def clean_path(name):
    parts = str(name).split('/')
    if any(p in ('', '.', '..') or '\0' in p or os.sep != '/' and (os.sep in p or ':' in p) for p in parts):
        raise ValueError('Invalid file name: ' + str(name))
    return parts


def is_wav(name):
    return name.lower().endswith('.wav')


def is_junk(name):
    return name.lower() in JUNK or name.startswith('._')


class Converter:
    """Each job builds its copy in a hidden folder, which gets its real name only when it is complete."""

    def __init__(self, downloads, home):
        self.downloads, self.home = downloads, Path(home)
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

    # ---- jobs
    def state(self):
        with self.lock:
            shown = ('id', 'name', 'active', 'files', 'done', 'converted', 'copied', 'kept', 'before', 'after', 'message', 'path')
            return {'ffmpeg': {**self.install, 'ready': bool(self.program)},
                    'jobs': [{k: job[k] for k in shown} for job in self.jobs.values()]}

    def begin(self, name, files=0):
        name = clean_path(name)
        if len(name) != 1:
            raise ValueError('Invalid folder name.')
        folder = Path(self.downloads.folders['flac'])
        folder.mkdir(parents=True, exist_ok=True)
        with self.lock:
            busy = {job['final'] for job in self.jobs.values() if job['active']}
            for n in itertools.count(1):
                final = folder / (name[0] + ' FLAC' + (' %d' % n if n > 1 else ''))
                if not final.exists() and final not in busy:
                    break
            part = folder / ('.' + final.name + '.converting')
            shutil.rmtree(part, ignore_errors=True)  # Left by a launcher that was closed during a conversion.
            part.mkdir()
            key = str(next(self.ids))
            self.jobs[key] = dict(id=key, name=name[0], active=True, files=int(files), done=0, converted=0, copied=0, kept=[],
                                  before=0, after=0, message='Converting', path=None, final=final, part=part,
                                  taken=set(), marks={}, running=0, problem='')
            return key

    def enter(self, key):
        with self.lock:
            job = self.jobs.get(str(key))
            if not job or not job['active'] or job['problem']:
                raise Cancelled('This conversion has stopped.')
            job['running'] += 1
            return job

    def leave(self, job, problem=''):
        """Once a job has a problem, the last step still running removes the incomplete copy."""
        with self.lock:
            job['running'] -= 1
            job['problem'] = job['problem'] or problem
            self.discard(job)

    def discard(self, job):
        if job['active'] and job['problem'] and not job['running']:
            shutil.rmtree(job['part'], ignore_errors=True)
            job.update(active=False, message=job['problem'])

    def cancel(self, key):
        with self.lock:
            job = self.jobs.get(str(key))
            if job and job['active']:
                job['problem'] = job['problem'] or 'Cancelled. Nothing was kept.'
                self.discard(job)

    def add(self, job, parts, source, place):
        """Put one file into the copy. place(source, target) stores a file unchanged."""
        target, name = job['part'].joinpath(*parts), '/'.join(parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        size = source.stat().st_size
        reason = None
        if name in (MANIFEST, OLD_MANIFEST):
            marks = json.loads(source.read_text(encoding='utf-8')).get('loops')
            with self.lock:
                job['marks'] = {**(marks if isinstance(marks, dict) else {}), **job['marks']}
                job['copied'] += 1
                job['done'] += 1
            return
        if is_wav(name):
            dest = name[:-4] + '.flac'
            with self.lock:
                free = dest.lower() not in job['taken']
                job['taken'].add(dest.lower())
            flac = target.with_name(parts[-1][:-4] + '.flac')
            try:
                if not free:
                    raise ValueError('another file already uses the name ' + flac.name)
                marks = encode(self.program, source, flac)
                with self.lock:
                    if marks:
                        job['marks'][dest] = marks
                    job['converted'] += 1
                    job['before'] += size
                    job['after'] += flac.stat().st_size
                    job['done'] += 1
                return
            except ValueError as exc:
                reason = str(exc)
                if free and flac.exists():
                    flac.unlink()
        place(source, target)
        with self.lock:
            if reason:
                job['kept'].append(name + ': ' + reason)
            else:
                job['taken'].add(name.lower())
                job['copied'] += 1
            job['done'] += 1

    def receive(self, key, name, stream, length):
        """One file of a dropped folder. The browser hides where the folder is, so it sends the contents."""
        parts = clean_path(name)
        job = self.enter(key)
        problem = ''
        temp = job['part'] / ('.incoming-%d' % next(self.ids))
        try:
            with temp.open('wb') as out:
                while length:
                    chunk = stream.read(min(length, 1 << 20))
                    if not chunk:
                        raise OSError('the browser stopped sending')
                    out.write(chunk)
                    length -= len(chunk)
            self.add(job, parts, temp, lambda source, target: source.replace(target))
        except Exception as exc:
            problem = 'Stopped at ' + name + ': ' + str(exc)
            raise
        finally:
            try:
                temp.unlink()
            except OSError:
                pass
            self.leave(job, problem)

    def finish(self, key):
        job = self.enter(key)
        problem = ''
        try:
            with self.lock:
                if job['running'] != 1 or job['done'] != job['files']:
                    raise ValueError('Some files are missing.')
                if job['marks']:
                    (job['part'] / MANIFEST).write_text(json.dumps(
                        {'format': 'Eminent FLAC loops v1', 'loops': dict(sorted(job['marks'].items()))}, indent=2), encoding='utf-8')
                job['part'].rename(job['final'])
                job.update(active=False, message='Ready', path=str(job['final']))
        except Exception as exc:
            problem = 'Stopped: ' + str(exc)
            raise
        finally:
            self.leave(job, problem)

    def choose(self):
        """Convert a folder picked in the system dialog, which is read where it is."""
        try:
            chosen = organ_downloads.pick_folder(Path.home(), 'Choose a folder to convert to FLAC')
        except OSError:
            raise ValueError('No folder dialog is available. Drop the folder on the page instead.')
        if chosen:
            self.start_folder(Path(chosen))

    def start_folder(self, source):
        source = source.resolve()
        if not source.is_dir() or not source.name:
            raise ValueError('Choose a folder.')
        output = Path(self.downloads.folders['flac']).resolve()
        if source == output or source in output.parents:
            raise ValueError('The FLAC folder is inside the folder you chose. Choose another folder for the FLAC copies.')
        key = self.begin(source.name)
        threading.Thread(target=self.convert_folder, args=(key, source), daemon=True).start()
        return key

    def convert_folder(self, key, source):
        problem = ''
        try:
            job = self.enter(key)
        except Cancelled:
            return
        try:
            job['message'] = 'Waiting for ffmpeg'
            self.get_ffmpeg()
            job['message'] = 'Converting'
            names = []

            def unreadable(exc):
                raise exc
            for directory, dirs, files in os.walk(str(source), onerror=unreadable):
                dirs[:] = [d for d in dirs if not (Path(directory) / d).is_symlink()]
                for file in files:
                    path = Path(directory) / file
                    if path.is_file() and not path.is_symlink() and not is_junk(file):
                        names.append(path.relative_to(source).as_posix())
            if not any(map(is_wav, names)):
                raise ValueError('There are no WAV files in this folder.')
            job['files'] = len(names)

            def one(name):
                if not job['problem']:
                    self.add(job, name.split('/'), source / name, shutil.copy2)
            # Other files come first, because a WAV gives way to a file that already has its FLAC name.
            with ThreadPoolExecutor(max_workers=os.cpu_count() or 1) as pool:
                for group in ([n for n in names if not is_wav(n)], [n for n in names if is_wav(n)]):
                    for future in [pool.submit(one, n) for n in sorted(group)]:
                        try:
                            future.result()
                        except Exception as exc:
                            job['problem'] = job['problem'] or 'Stopped: ' + str(exc)
        except Exception as exc:
            problem = str(exc)
        self.leave(job, problem)
        try:
            self.finish(key)
        except (Cancelled, OSError, ValueError):
            pass
