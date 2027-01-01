"""Download organ files from a fixed list of sites into folders the user chooses."""
import errno
import http.client
import json
import os
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

BASE = Path.home() / 'MIDI Organ Studio'
FOLDERS = {'eminent': BASE / 'Eminent voices', 'sampled': BASE / 'Sampled organs', 'aeolus': BASE / 'Aeolus',
           'flac': BASE / 'FLAC'}
PALO = 'https://familjenpalo.se/sites/default/files/sampleset/packages/'
PALO_PAGE = 'https://familjenpalo.se/vpo/download/'
BY_SA = 'Creative Commons BY-SA 2.5 Sweden. Credit Lars Palo and share changes under the same licence.'
BY_SA_4 = 'Creative Commons BY-SA 4.0. Credit Lars Palo and share changes under the same licence.'


def palo(key, name, file, size, licence=BY_SA):
    return dict(id=key, type='sampled', name=name, folder=name, url=PALO + file, size=size,
                page=PALO_PAGE, licence=licence)


# Only these addresses can be downloaded. The page sends an id, never a URL.
CATALOG = [
    dict(id='eminent-register', type='eminent', name='Eminent register library (over 700 voices)', folder='Register',
         url='https://www.eminent-orgeln.de/upload/downloads/Register.zip', size='',
         page='https://www.eminent-orgeln.de/downloads.html',
         licence='The site states no licence. Treat the voices as Eminent property: use them yourself, do not pass them on.'),
    palo('palo-burea-choir', 'Bureå Church choir organ', 'BureaChoir20160108.orgue', '643 MB'),
    palo('palo-burea', 'Bureå Church', 'BureaChurch.orgue', '818 MB',
         BY_SA.replace('Lars Palo', 'Lars Palo and Graham Goode')),
    palo('palo-pitea', 'Piteå School of Music', 'PiteaMHS20250727.orgue', '1 GB'),
    palo('palo-bygdsiljum', 'Bygdsiljum Church', 'BygdsiljumChurch.orgue', '1.7 GB', BY_SA_4),
    palo('palo-norrfjarden', 'Norrfjärden Church baroque organ', 'NorrfjardenChurch.orgue', '2 GB', BY_SA_4),
    palo('palo-jukkasjarvi-ab', 'Jukkasjärvi Church (AB)', 'JukkasjarviChurchAB20241202.orgue', '2.1 GB', BY_SA_4),
    palo('palo-jukkasjarvi-nc', 'Jukkasjärvi Church (NC)', 'JukkasjarviChurchNC20250613.orgue', '2.1 GB', BY_SA_4),
    dict(id='aeolus-plugin', type='aeolus', name='Aeolus plugin organ (4 divisions, 54 stops)', folder='Aeolus plugin organ',
         url='https://codeload.github.com/Archie3d/aeolus_plugin/zip/refs/heads/master', size='50 MB',
         keep=('Resources/stops/', 'Resources/configs/', 'LICENSE.txt'),
         page='https://github.com/Archie3d/aeolus_plugin', licence='GNU GPL version 3.'),
]
ITEMS = {item['id']: item for item in CATALOG}
# What the page can open from the disk, with the title of the dialog.
SOURCES = {'sampled': 'Choose the folder of a sampled organ', 'eminent': 'Choose the folder of Eminent voices',
           'aeolus': 'Choose the folder of an Aeolus organ', 'midi': 'Choose a MIDI file'}
MAX_UNPACKED = 20 * 1024 ** 3


class Cancelled(ValueError):
    pass


def bare(host):
    return host[4:] if host and host.startswith('www.') else host


class SameHostRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if new.scheme != 'https' or bare(new.hostname) != bare(old.hostname):
            raise ValueError('The site redirected to an unexpected address: ' + newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_url(url, start=0):
    context = ssl.create_default_context()
    # Python from python.org on macOS starts without certificates; use the system's.
    if not context.cert_store_stats()['x509_ca'] and Path('/etc/ssl/cert.pem').is_file():
        context.load_verify_locations('/etc/ssl/cert.pem')
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), SameHostRedirect)
    headers = {'User-Agent': 'MIDI-Organ-Studio'}
    if start:
        headers['Range'] = 'bytes=%d-' % start
    return opener.open(urllib.request.Request(url, headers=headers), timeout=60)


def fetch(url, part, job, check, attempts=6):
    """Download to a file. Sites drop long transfers, so continue from where one stopped."""
    failures = 0
    with part.open('wb') as out:
        while True:
            start, problem = job['received'], None
            try:
                with open_url(url, start) as response:
                    if start and response.status != 206:  # The site cannot resume: start again.
                        out.seek(0)
                        out.truncate()
                        job['received'] = 0
                    if not job['total']:
                        job['total'] = int(response.headers.get('Content-Length') or 0)
                        if job['total'] > shutil.disk_usage(part.parent).free:
                            raise ValueError('Not enough disk space for this download.')
                    job['message'] = 'Downloading'
                    while True:
                        check()
                        chunk = response.read(1 << 18)
                        if not chunk:
                            break
                        out.write(chunk)
                        job['received'] += len(chunk)
            except urllib.error.HTTPError as exc:
                if exc.code < 500:
                    raise ValueError('The site answered "%s %s".' % (exc.code, exc.reason))
                problem = exc
            except (OSError, http.client.HTTPException) as exc:
                if out.closed or isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
                    raise
                problem = exc
            if not problem and (not job['total'] or job['received'] >= job['total']):
                if job['total'] and job['received'] != job['total']:
                    raise ValueError('The site sent more data than announced.')
                return
            # Only attempts that brought nothing new count towards giving up.
            failures = failures + 1 if job['received'] - start < 1 << 20 else 0
            if failures >= attempts:
                raise ValueError('The connection keeps closing. Try again later.')
            job['message'] = 'Reconnecting'
            for _ in range(2 ** failures * 2):
                check()
                time.sleep(.5)


def entry_name(item):
    """Undo zipfile's guess that names without the UTF-8 mark are in the old DOS character set."""
    if not item.flag_bits & 0x800:
        raw = item.filename.encode('cp437', 'replace')
        for encoding in ('utf-8', 'cp1252'):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                pass
    return item.filename


def unpack(archive_path, dest, keep=None, check=lambda: None):
    with zipfile.ZipFile(archive_path) as archive:
        entries = []
        for item in archive.infolist():
            parts = PurePosixPath(entry_name(item).replace('\\', '/')).parts
            if keep:  # Drop the wrapper directory, then keep only the listed parts.
                parts = parts[1:]
                if not '/'.join(parts).startswith(keep):
                    continue
            if item.is_dir() or not parts or '__MACOSX' in parts:
                continue
            target = dest.joinpath(*parts)
            if '..' in parts or parts[0].startswith('/') or dest.resolve() not in target.resolve().parents:
                raise ValueError('Unsafe path in archive: ' + item.filename)
            entries.append((item, target))
        size = sum(item.file_size for item, _ in entries)
        if not entries:
            raise ValueError('The archive holds none of the expected files.')
        if size > min(MAX_UNPACKED, shutil.disk_usage(dest).free):
            raise ValueError('Not enough disk space to unpack %.1f GB.' % (size / 1e9))
        for item, target in entries:
            check()
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as source, target.open('wb') as out:
                shutil.copyfileobj(source, out, 1 << 20)


def pick_folder(start, prompt='Choose the download folder', midi=False):
    """Show the system dialog for a folder, or for a MIDI file. Returns None if cancelled; raises OSError if there is none."""
    if sys.platform == 'darwin':
        what = 'file of type {"mid", "midi", "public.midi-audio"}' if midi else 'folder'
        script = 'on run argv\nactivate\nPOSIX path of (choose ' + what + ' with prompt item 1 of argv default location POSIX file (item 2 of argv))\nend run'
        command = ['osascript', '-e', script, prompt, str(start)]
    elif sys.platform == 'win32':
        script = ('[Console]::OutputEncoding=[Text.Encoding]::UTF8;Add-Type -AssemblyName System.Windows.Forms;'
                  '$d=New-Object System.Windows.Forms.FolderBrowserDialog;$d.SelectedPath=$env:ORGAN_START;$d.Description=$env:ORGAN_PROMPT;'
                  '$w=New-Object System.Windows.Forms.Form -Property @{TopMost=$true};'
                  "if($d.ShowDialog($w) -eq 'OK'){$d.SelectedPath}")
        if midi:
            script = ('[Console]::OutputEncoding=[Text.Encoding]::UTF8;Add-Type -AssemblyName System.Windows.Forms;'
                      '$d=New-Object System.Windows.Forms.OpenFileDialog;$d.InitialDirectory=$env:ORGAN_START;$d.Title=$env:ORGAN_PROMPT;'
                      "$d.Filter='MIDI files|*.mid;*.midi|All files|*.*';"
                      '$w=New-Object System.Windows.Forms.Form -Property @{TopMost=$true};'
                      "if($d.ShowDialog($w) -eq 'OK'){$d.FileName}")
        command = ['powershell', '-NoProfile', '-STA', '-Command', script]
    elif midi:
        command = ['zenity', '--file-selection', '--title=' + prompt, '--filename=' + str(start) + '/',
                   '--file-filter=MIDI files | *.mid *.midi *.MID *.MIDI', '--file-filter=All files | *']
    else:
        command = ['zenity', '--file-selection', '--directory', '--title=' + prompt, '--filename=' + str(start) + '/']
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, 'ORGAN_START': str(start), 'ORGAN_PROMPT': prompt})
    errors = result.stderr.decode('utf-8', 'replace').strip()
    if sys.platform == 'darwin' and result.returncode and '-128' not in errors:  # -128 is the Cancel button.
        raise OSError(errors)
    return result.stdout.decode('utf-8', 'replace').strip() or None


def existing(folder):
    """The folder, or the nearest one above it that exists, for example while a disk is not connected."""
    folder = Path(folder)
    while not folder.is_dir() and folder != folder.parent:
        folder = folder.parent
    return folder


class Downloads:
    def __init__(self, settings, on_installed=lambda item, path: None):
        self.settings, self.on_installed = Path(settings), on_installed
        self.lock = threading.RLock()
        self.jobs = {}
        try:
            saved = json.loads(self.settings.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}

        def paths(key, allowed):
            values = saved.get(key)
            return {k: v for k, v in (values if isinstance(values, dict) else {}).items()
                    if k in allowed and isinstance(v, str)}
        self.folders = {**{k: str(v) for k, v in FOLDERS.items()}, **paths('folders', FOLDERS)}
        self.installed = paths('installed', ITEMS)
        self.main_folders = paths('main_folders', SOURCES)  # Where the next dialog of each kind starts.
        self.opened = {}

    def save(self):
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        part = self.settings.with_suffix('.tmp')
        part.write_text(json.dumps({'folders': self.folders, 'installed': self.installed,
                                    'main_folders': self.main_folders}, indent=2), encoding='utf-8')
        part.replace(self.settings)

    def set_folder(self, kind, text):
        if kind not in FOLDERS:
            raise ValueError('Unknown file type.')
        path = Path(str(text).strip()).expanduser()
        if not str(text).strip() or not path.is_absolute():
            raise ValueError('Enter a full folder path.')
        path.mkdir(parents=True, exist_ok=True)
        if not os.access(path, os.W_OK):
            raise ValueError('That folder is read-only.')
        with self.lock:
            self.folders[kind] = str(path)
            self.save()

    def choose_folder(self, kind):
        if kind not in FOLDERS:
            raise ValueError('Unknown file type.')
        try:
            chosen = pick_folder(existing(self.folders[kind]))
        except OSError:
            raise ValueError('No folder dialog is available. Type the folder path instead.')
        if chosen:
            self.set_folder(kind, chosen)

    def open(self, kind):
        """Let the user choose an organ folder or MIDI file, and remember the folder that holds it."""
        if kind not in SOURCES:
            raise ValueError('Unknown file type.')
        midi = kind == 'midi'
        start = existing(self.main_folders.get(kind) or self.folders.get(kind) or Path.home())
        try:
            chosen = pick_folder(start, SOURCES[kind], midi)
        except OSError:
            return {'dialog': False}  # The page then shows the dialog of the browser.
        if not chosen:
            return {'cancelled': True}
        chosen = Path(chosen)
        with self.lock:
            self.main_folders[kind] = str(chosen.parent)
            try:
                self.save()
            except OSError:
                pass  # The organ can be played even if its folder cannot be remembered.
            key = 'opened-%d' % len(self.opened)
            # Of a MIDI file's folder only the file itself is served.
            self.opened[key] = chosen
        if midi:
            files = [{'path': chosen.name, 'size': chosen.stat().st_size}]
        else:
            os.listdir(chosen)  # Say so if the system denies access; the search below would find nothing.
            files = self.files(key)
        return {'id': key, 'name': chosen.name, 'files': files}

    def path(self, key):
        """Folder of an installed or opened organ, or None if it is missing."""
        value = self.opened.get(key) or self.installed.get(key)
        return Path(value) if value and Path(value).is_dir() else None

    def state(self):
        with self.lock:
            items = []
            for item in CATALOG:
                path = self.path(item['id'])
                items.append({**{k: item[k] for k in ('id', 'type', 'name', 'size', 'url', 'page', 'licence')},
                              'path': str(path) if path else None, 'job': dict(self.jobs.get(item['id'], {}))})
            return {'folders': dict(self.folders), 'items': items}

    def start(self, key):
        if key not in ITEMS:
            raise ValueError('Unknown download.')
        with self.lock:
            if self.jobs.get(key, {}).get('active'):
                return
            self.jobs[key] = dict(active=True, received=0, total=0, message='Connecting…', cancel=False)
            folder = Path(self.folders[ITEMS[key]['type']])
        threading.Thread(target=self.run, args=(ITEMS[key], folder), daemon=True).start()

    def cancel(self, key):
        with self.lock:
            if key in self.jobs:
                self.jobs[key]['cancel'] = True

    def run(self, item, folder):
        job, final = self.jobs[item['id']], folder / item['folder']
        part, unpacked = folder / ('.' + item['id'] + '.part'), folder / ('.' + item['id'] + '.unpacking')

        def check():
            if job['cancel']:
                raise Cancelled
        try:
            folder.mkdir(parents=True, exist_ok=True)
            # A finished folder appears only by the rename below, so an existing one is complete.
            if not final.is_dir():
                fetch(item['url'], part, job, check)
                job['message'] = 'Unpacking'
                shutil.rmtree(unpacked, ignore_errors=True)
                unpacked.mkdir()
                unpack(part, unpacked, item.get('keep'), check)
                unpacked.rename(final)
            with self.lock:
                self.installed[item['id']] = str(final)
                self.save()
            self.on_installed(item, final)
            job['message'] = 'Ready'
        except Cancelled:
            job['message'] = 'Cancelled'
        except zipfile.BadZipFile:
            job['message'] = 'Failed: the site did not return a valid archive. Open its page to check.'
        except Exception as exc:
            job['message'] = 'Failed: ' + str(exc)
        finally:
            for leftover in (part,):
                try:
                    leftover.unlink()
                except OSError:
                    pass
            shutil.rmtree(unpacked, ignore_errors=True)
            job['active'] = False

    def files(self, key):
        root = self.path(key)
        if not root:
            raise ValueError('That download is missing.')
        return [{'path': p.relative_to(root).as_posix(), 'size': p.stat().st_size}
                for p in sorted(root.rglob('*')) if p.is_file() and not p.is_symlink()]

    def file(self, key, name):
        opened = self.opened.get(key)
        if opened and opened.is_file():
            return opened if name == opened.name else None
        root = self.path(key)
        if not root:
            return None
        path = (root / name).resolve()
        return path if root.resolve() in path.parents and path.is_file() else None
