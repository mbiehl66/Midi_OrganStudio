"""Ask at startup which browser shows the app, and remember the answer."""
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

TITLE = 'MIDI Organ Studio'
PROMPT = 'Which browser should open MIDI Organ Studio?'
# Safari is left out because it has no MIDI.
MAC = ('Firefox', 'Firefox Developer Edition', 'Firefox Nightly', 'Google Chrome', 'Google Chrome Beta', 'Chromium',
       'Microsoft Edge', 'Brave Browser', 'Opera', 'Vivaldi', 'Arc')
LINUX = (('Firefox', ('firefox',)), ('Google Chrome', ('google-chrome', 'google-chrome-stable')),
         ('Chromium', ('chromium', 'chromium-browser')), ('Microsoft Edge', ('microsoft-edge', 'microsoft-edge-stable')),
         ('Brave', ('brave-browser', 'brave')), ('Opera', ('opera',)), ('Vivaldi', ('vivaldi', 'vivaldi-stable')))

MAC_DIALOG = '''on run argv
activate
set picked to choose from list (items 3 thru -1 of argv) with title (item 1 of argv) with prompt "%s" default items {item 2 of argv} OK button name "Open" cancel button name "Cancel"
if picked is false then return ""
return item 1 of picked
end run''' % PROMPT

# No double quotes: they do not survive the PowerShell command line reliably.
WINDOWS_DIALOG = '''$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
$f=New-Object System.Windows.Forms.Form
$f.Text=$env:ORGAN_TITLE
$f.Font=New-Object System.Drawing.Font('Segoe UI',10)
$f.ClientSize=New-Object System.Drawing.Size(380,270)
$f.FormBorderStyle='FixedDialog'
$f.MaximizeBox=$false
$f.MinimizeBox=$false
$f.StartPosition='CenterScreen'
$f.TopMost=$true
$t=New-Object System.Windows.Forms.Label
$t.Text=$env:ORGAN_PROMPT
$t.SetBounds(16,14,348,24)
$l=New-Object System.Windows.Forms.ListBox
$l.SetBounds(16,44,348,170)
$l.Items.AddRange($env:ORGAN_CHOICES.Split('|'))
$l.SelectedItem=$env:ORGAN_LAST
$o=New-Object System.Windows.Forms.Button
$o.Text='Open'
$o.DialogResult='OK'
$o.SetBounds(168,226,94,30)
$c=New-Object System.Windows.Forms.Button
$c.Text='Cancel'
$c.DialogResult='Cancel'
$c.SetBounds(270,226,94,30)
$l.Add_DoubleClick({$f.DialogResult='OK'})
$f.Controls.AddRange(@($t,$l,$o,$c))
$f.AcceptButton=$o
$f.CancelButton=$c
$f.Add_Shown({$f.Activate();$l.Focus()})
if($f.ShowDialog() -eq 'OK'){$l.SelectedItem}'''


def windows_browsers():
    import winreg
    found = {}
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, r'SOFTWARE\Clients\StartMenuInternet') as clients:
                keys = [winreg.EnumKey(clients, i) for i in range(winreg.QueryInfoKey(clients)[0])]
                for key in keys:
                    try:
                        name = winreg.QueryValue(clients, key) or key
                        program = winreg.QueryValue(clients, key + r'\shell\open\command').strip().strip('"')
                    except OSError:
                        continue
                    if key.upper() != 'IEXPLORE.EXE' and Path(program).is_file():
                        found.setdefault(name, [program])
        except OSError:
            continue
    return found


def browsers():
    """Installed browsers: their names, with the command that opens an address in each."""
    if sys.platform == 'darwin':
        found = {}
        for name in MAC:
            for folder in (Path('/Applications'), Path.home() / 'Applications'):
                if (folder / (name + '.app')).is_dir():
                    found.setdefault(name, ['open', '-a', str(folder / (name + '.app'))])
        return found
    if sys.platform == 'win32':
        return windows_browsers()
    paths = ((name, next(filter(None, map(shutil.which, commands)), None)) for name, commands in LINUX)
    return {name: [path] for name, path in paths if path}


def ask(names, last):
    """Show the window. Returns None if cancelled; raises OSError if it cannot be shown."""
    env = dict(os.environ)
    if sys.platform == 'darwin':
        command = ['osascript', '-e', MAC_DIALOG, TITLE, last, *names]
    elif sys.platform == 'win32':
        command = ['powershell', '-NoProfile', '-STA', '-Command', WINDOWS_DIALOG]
        env.update(ORGAN_TITLE=TITLE, ORGAN_PROMPT=PROMPT, ORGAN_CHOICES='|'.join(names), ORGAN_LAST=last)
    else:
        command = ['zenity', '--list', '--radiolist', '--title=' + TITLE, '--text=' + PROMPT, '--ok-label=Open',
                   '--width=380', '--height=320', '--hide-header', '--column=', '--column=Browser']
        for name in names:
            command += ['TRUE' if name == last else 'FALSE', name]
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
    # zenity also returns 1 when cancelled.
    if result.returncode and not (command[0] == 'zenity' and result.returncode == 1):
        raise OSError('The browser window could not be shown.')
    chosen = result.stdout.decode('utf-8', 'replace').strip()
    return chosen if chosen in names else None


def launch(command, url):
    if command[0] == 'open':
        if subprocess.run([*command, url]).returncode:
            raise OSError('The browser did not open.')
    else:
        # In its own session, so that Ctrl+C in the terminal does not close the browser too.
        subprocess.Popen([*command, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)


def open_app(url, memory):
    """Ask, then open the app. Without a window or a known browser, use the default browser."""
    try:
        found = browsers()
        if not found:
            raise OSError('No known browser found.')
        try:
            last = Path(memory).read_text(encoding='utf-8').strip()
        except (OSError, ValueError):
            last = ''
        chosen = ask(list(found), last if last in found else next(iter(found)))
        if chosen is None:
            print('No browser opened. The app is running: open ' + url + ' yourself, or press Ctrl+C to stop it.', flush=True)
            return
        launch(found[chosen], url)
    except OSError as exc:
        print('%s Using the default browser.' % exc, flush=True)
        webbrowser.open(url)
        return
    try:
        Path(memory).parent.mkdir(parents=True, exist_ok=True)
        Path(memory).write_text(chosen, encoding='utf-8')
    except OSError:
        pass  # It only sets which browser is selected next time.
