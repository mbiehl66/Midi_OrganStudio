# MIDI Organ Studio

Browser-based virtual organ, voicing editor and MIDI performance studio.

## Download and run v0.52

[Download the complete repository ZIP](https://github.com/mbiehl66/Midi_OrganStudio/archive/refs/heads/main.zip), extract it, and open a terminal in the extracted directory. Alternatively clone the repository with Git.

Requirements: Python 3 (standard library only; Python 3.8+ recommended), and a Web MIDI-capable browser such as Chromium/Chrome or Firefox. No Python packages or native audio plugins are required. The app runs on the local computer; no sound files or MIDI messages are uploaded by the launcher.

- macOS: double-click `Launch Organ Studio.command` (if necessary run `chmod +x "Launch Organ Studio.command"` first), or run `python3 launch.py`.
- Windows: double-click `Launch Organ Studio.bat`, or run `py -3 launch.py`.
- Linux: run `python3 launch.py`.

At every start a window lists the browsers on your computer. Choose one and press **Open**; your last choice is already selected. Safari is not listed because it has no MIDI. **Cancel** opens nothing and leaves the app running at http://127.0.0.1:8765/. If the window cannot be shown (on Linux it needs `zenity`), the default browser opens. `--no-browser` skips the window. Grant MIDI permission when prompted. Keep the terminal running; Ctrl+C stops the server. If port 8765 is occupied, use `python3 launch.py --port 0` (on Windows use `py -3`) and open the printed address. A separate installer is unnecessary for this browser application.

### MIDI permission

Switch the organ or MIDI interface on **before** you start the browser. When the browser asks about MIDI, choose **Allow**.

Firefox needs extra care:

- It asks only if it finds a MIDI device. It looks once per run, so after connecting a device, quit Firefox completely and open it again. On a Mac use **⌘Q**: closing the windows leaves Firefox running, and reloading the page does not help ([Mozilla bug 1802149](https://bugzilla.mozilla.org/show_bug.cgi?id=1802149)). Without a device it refuses after 3 to 13 seconds and never asks.
- Tick **Remember this decision** before you choose Allow. The box starts unticked, and without it Firefox asks again later. The app then connects by itself at every start.
- The answer applies to one address. Keep the default port and open `http://127.0.0.1:8765/`, not `localhost`.
- Start the app with its launcher. If you double-click the HTML file, Firefox has no MIDI on that page; the address bar must show `http://127.0.0.1:8765/`, not `file://`.
- SysEx is a separate permission. The app asks for it only if you tick the SysEx option.
- To undo a block, click the icon at the left of the address bar, remove the MIDI entry and reload.

### Eminent voices

The public source deliberately excludes the proprietary manufacturer voice bank. **Utilities**, **Downloads** can fetch it from Eminent's site and load it at every start. To use a copy you already have, download [Register.zip](https://www.eminent-orgeln.de/upload/downloads/Register.zip) directly. It is also on [Eminent's downloads page](https://www.eminent-orgeln.de/downloads.html), near the bottom under "Sonstige Downloads" as **Register Download**. To load the complete local bank at startup, run:

```bash
python3 launch.py --library "$HOME/Downloads/Register.zip"
```

On Windows use `py -3 launch.py --library "C:\Users\YourName\Downloads\Register.zip"`. An extracted ERM directory is also accepted. Keep the original collection structure for the best default stop matches. The launcher also checks the local ERM library directory used by the macOS helper (on other platforms, ~/.midi-organ-studio/ERM Library). Without a library the app starts with a blank editor register and unassigned ERM voices; import local files in the Virtual organ tab. No proprietary data is needed for the sampled or experimental synthesis modes.

### Utilities tab

**Utilities** holds Downloads, the FLAC converter, the MIDI sniffer and the MIDI settings.

#### Downloads

Open **Downloads** to fetch organ files straight from their publishers. Each type has its own folder, which you can change with **Choose…** or by typing a path. The launcher remembers the folders and the installed organs in `settings.json` beside the local ERM library directory.

| Type | Default folder | One-click downloads |
| --- | --- | --- |
| Eminent voices | `~/MIDI Organ Studio/Eminent voices` | Register library, over 700 voices |
| Sampled organs | `~/MIDI Organ Studio/Sampled organs` | Seven GrandOrgue sets by Lars Palo (640 MB to 2.2 GB each) |
| Aeolus | `~/MIDI Organ Studio/Aeolus` | The Aeolus plugin organ (54 stops) |

Interrupted transfers continue where they stopped. While a set is unpacked it needs about twice its size in free space. Other sites are linked only, because they require an order or publish each set under its own terms.

Rights stay with the publishers. Eminent's site states no licence for its voices, so use them yourself and do not pass them on. The Lars Palo sets are Creative Commons BY-SA. The Aeolus plugin is GPL version 3. This page needs the launcher; without it only the website links work.

#### FLAC converter

Drop an organ folder on **WAV to FLAC**, and every WAV file in it, subfolders included, is replaced by a smaller FLAC file with the same sound. All other files stay, so the folder remains a complete organ. **FLAC to WAV** turns it back.

- A file is deleted only after its replacement is checked. Each new FLAC file is converted back and must equal the original WAV file byte for byte. FLAC files are checked against their own checksum.
- The FLAC files hold everything that was in the WAV files, with loops and release markers, in the form that `flac --keep-foreign-metadata` uses.
- Files that cannot be converted without loss stay as they are and are listed: 32-bit and floating-point WAV, WavPack files named `.wav` (they are already compressed), and FLAC files with tags or pictures.
- This app plays an organ from either format, although its `.organ` file names WAV files. Other organ programs may not, so convert back for them.
- Chrome and Edge ask whether the page may save changes to the folder. They do not allow whole system folders such as Documents, only folders inside them. Firefox cannot change a dropped folder: use **Choose folder…** there, which opens a dialog from the launcher.
- The page must come from the launcher (`http://127.0.0.1:8765/`); opened as a file it cannot convert.
- The app uses the ffmpeg on your computer. If there is none, the first conversion downloads one (20 to 70 MB) from the [imageio-ffmpeg](https://pypi.org/project/imageio-ffmpeg/) packages, checks its checksum and keeps it beside `settings.json`. ffmpeg is under the GPL.

### Virtual organ screen

- **Console**: stops by division from the pedal on the left to the Swell on the right, numbered combinations and one on-screen keyboard per division. The Great sits in the middle, the Swell above it, the Choir below it if the organ has one, and the pedalboard at the bottom. Within a division the stops go by pipe size, the longest first, and within one size from flutes to principals, strings and mutations. Then come the mixtures, the reeds and the couplers. **Stop arrangement** can restore the original order. To store a combination press **Set**, then a number. Each organ keeps its own combinations. With Eminent voices each stop shows the loaded voice, with the name of the physical switch below it if the switches are coupled.
  - A stop must be on before a key sounds. The console says so when a key stays silent. The stops of your organ do not switch the virtual ones, so the virtual organ can complement what the organ plays itself.
  - The keyboards light every key that is down, whether you play it at the organ, on the screen or from a MIDI file. **MIDI** and **Physical organ** show the same keyboards.
  - The computer keys A to K play the keyboard you clicked last, at first the Great.
  - **Tremulant**: one for every manual, whatever the organ and its number of manuals. Aeolus and sampled organs without a usable tremulant of their own get the app's: the level swings 5.5 times a second. Set the **Speed** of all tremulants in **Utilities**, **MIDI settings**. **Auto Bass**: while no pedal is down, the lowest key on the Great, up to F4, also plays the pedal stops. Both can follow the switches of your organ (see **Physical stop control**).
  - **Gen. Cancel** switches all stops, couplers and tremulants off. **HR** (hand registration) goes back from a combination to the stops you set by hand; pressed again, it cancels them too.
  - **Pleno** draws a majestic full organ instead of a literal tutti: principals or the nearest stops from 8′ to 2′, mixtures and trumpets, 16′ on the Great and in the pedal, and all manuals coupled to the Great. Celestes, solo reeds, cornets, mutations, 32′ stops and tremulants stay off. **HR**, or Pleno again, brings back your own stops.
  - **RO** and **Barok** choose a romantic or baroque intonation; press again for the normal sound. With Eminent voices each stop takes the best match from the library folders named Romantisch or Barok, and your own choice of voices is kept. Aeolus pipes get a darker tone with slower speech, or a brighter one with more chiff. Sampled organs get a warmer or brighter tone.
- **Sounds**: load or assign voices and organs.
- **Volume and voicing**: balance, tone and response. **Balance** gives every instrument the same volume: on loading, the app measures a principal 8′ on each manual and a flute 16′ or 8′ in the pedal, or the nearest stop, and sets each division to match. Its three sliders are your own balance and apply to all instruments. Eminent voices stop at key-off without added reverb, because the organ supplies its own. Under **Response** you can choose slower attacks, the original releases, some added room, or a long sound buffer from the start. Otherwise the buffer starts short, for a quick response. After two dropouts within a minute the app makes it longer by itself, with a short break in the sound, and remembers that. Sampled organs keep their recorded releases. They play through a longer sound buffer of their own, and the **Sampled organ** panel counts dropouts since the organ was opened. Their level goes down once when a full chord needs more room, and stays there until you change the volume. They also keep their recorded tuning and temperament; only pitch corrections that the author of a set wrote into its `.organ` file (`PitchTuning`) are applied, once, while a stop loads.
- **Physical stop control**: the stops of your organ and the virtual stops are separate. The **Physical organ** screen shows what is switched on at the organ, also when you moved a switch while another screen was open. Tick **The stops of my organ switch the virtual stops too** to couple them; the assignments then appear below. The organ reports a switch only when it moves, so a stop that was already on when you connected must be switched off and on once.

### MIDI: player and recorder

**Play and record on** chooses between the virtual organ and your physical organ, for both parts of the screen.

- **MIDI player**: a file plays each track on one keyboard, which you can change. Channels 1, 2 and 4 are the Swell, Great and Pedal. If a file has nothing on channel 4, its fourth track, or a track named pedal, goes to the Pedal.
- **MIDI recorder**: **Record** takes down every key and every stop change, from the organ or the screen. You can open the **Virtual organ** screen meanwhile to change stops there. The metronome has a tempo, a time signature, a volume and a count-in of one or two bars. In 6/8 and the like the tempo counts eighths. Keys played during the count-in are kept as a pickup. Without count-in and metronome, bar 1 begins with your first key.
- **Quantize keys to** moves the keys to the nearest quarter, eighth, sixteenth, thirty-second or triplet. It follows the metronome's tempo, so play to the metronome. The recording itself stays as played: try another value and press **Play recording** again. A key released as the next one goes down moves with it, so legato stays legato. **Key releases too** puts the releases on the grid as well.
- **Save MIDI file** writes a standard file with a track for each keyboard and one for the stops. In this app the stops change as recorded. On another organ than the one you recorded, the stops assigned to the same physical switches are used. Other programs see the stops as controllers on channel 5. Only the last recording survives a reload, so save the ones you want to keep.
- A physical organ reports a stop only when it moves. Before you record on it, switch the stops that are already on off and on once.

### Where the dialogs open

When you choose an organ folder, the app remembers the folder above it, so the next dialog shows all your organs of that kind. Sampled organs, Eminent voices and Aeolus each have their own. For MIDI files it remembers the folder that holds the file. Until you have chosen something, the organ dialogs start in the download folder of that kind. The folders are kept in `settings.json`. This needs the launcher; without it, or if no system dialog is available (on Linux it needs `zenity`), the browser shows its own dialog and decides where it starts.

### Automatic stop assignment

- **Eminent voices**: under **Sounds**, press **Choose voice folder…** and pick the top folder of your .erm collection, subfolders included. Each stop of your organ gets the voice that fits best by name, pitch and division. **Prefer voices from** gives one subfolder priority, and the other folders fill the gaps. The list below lets you change any voice. The choices stay in this browser and return at the next start.
- **Aeolus**: set **Sound source** to **Aeolus organ**, then under **Sounds** press **Choose Aeolus folder…** and pick the unzipped folder. If the browser asks whether to upload the files, press **Upload**: they stay on your computer. **Volume and voicing** has controls for **Brightness**, **Natural variation** (small differences between pipes and a slow drift in pitch), **Chiff** (the breath of air as a pipe starts) and **Attack** (how long a pipe takes to speak).
- **General Cancel**: the button on your organ also clears the virtual organ if the two are coupled and the organ switches its stops off together. If it sends a message of its own, teach it under **Physical stop control**.
- **Buttons of the organ**: the row **Buttons** on the Physical organ tab follows the presets, **Pleno**, **Gen. Cancel**, **HR**, **RO** and **Barok** of your organ.
  - If the organ reports every stop that a button moves, the stops on screen follow and nothing has to be taught.
  - If it sends a message of the button instead, teach it once: click the button on screen, then press it at the organ. Or press it at the organ and choose its name in the yellow bar. Afterwards a click on screen sends the same message to the organ.
  - Such a message does not say which stops a preset sets. Set them on screen as they are at the organ and press **Keep these stops**. Presets of other memory banks count only if the organ sends the same message for them.
  - With the stops coupled, the virtual organ follows the buttons too. A preset recalls the virtual combination of the same number, or if that is empty the stops kept for the preset.
- **Output to the organ**: on the Physical organ tab, **To the organ** shows the MIDI output in use. If it is empty or wrong, choose another one and press **Play a test note** with a Great stop on. **Try every output** plays on one output after the other until you press **I hear it**. **Copy MIDI report** collects what is needed for help. The choice is remembered.
- **Switches on the Physical organ tab**: the line above the stops shows what the organ sends, and the matching stop follows. If the organ sends on another input than the selected one, the tab says so and offers that input. If keys arrive but no switch does, it offers to listen for SysEx too. An unknown switch can be taught there: choose the stop, press **Teach**, then switch it off at the organ.
- **Sampled organs and Aeolus**: an organ opens **As built**, with every stop it has, on its own divisions. **Your organ** arranges it like your physical organ instead: each of your stops gets the voice that fits best, as with Eminent voices. If a division has none, a voice of another division is borrowed. The Console then shows each voice with the name of your stop below it. **Change voices** lists all assignments; changes are kept for that organ. Each arrangement keeps its own combinations.

Matches are labelled exact, close or loose. A physical stop without a reasonable equivalent stays unassigned and is listed. Matching uses the names only, in English, German, Dutch, French and Swedish. It does not listen to the sound.

### Features


- Virtual organ: live MIDI input, Eminent ERM synthesis, unencrypted GrandOrgue .organ sets with WAV, FLAC or lossless WavPack samples, Aeolus pipe models and imported pipe/organ definitions.
- Compact division-based stop layout, automatic and editable physical-stop mapping, and saved ERM organ configurations.
- A MIDI file plays on when you open another screen; pause it in the navigation bar.
- **MIDI sniffer** in **Utilities**: lists every message from all connected MIDI inputs and every message the app sends, with the note, controller or stop it stands for. It can filter by direction, type, channel or text, show each different message once with a count, and save the recording to a file and load it again. The newest message is always on top; press **Pause display** to read older ones. **Use recorded switches for the connected organ** finds the switches in a recording that were moved on and off, and saves them as the messages of your stops. For any other message press **Use…** beside it, to give it to a stop or send it to the organ. Clock and active sensing are hidden at first. SysEx appears only if you tick **Request SysEx** in **MIDI settings** and connect again. It sees this app's own traffic, not what other programs exchange.
- MIDI player and recorder, and a separate physical-organ MIDI mode; register editor and calibration controls.
- Aeolus voices use the app's own sound engine. It follows the pipe files for the character of each stop, tuning differences, drift and position. High overtones and the time a pipe takes to speak are corrected to what recordings of a church organ show, because the files alone sound dull and start with a click. Pipes speak at least four times as fast as in that church; **Attack** at 400% brings its times back. The shape of the start and the end of a note follow measurements of 146 recorded pipes (Lars Palo's set of Bureå Church; no recordings are included). Reeds are moved most of the way towards the recorded reeds of that organ: a weaker fundamental, stronger and less even overtones, and a slight wavering that **Natural variation** controls. **After key-off** sets how long a pipe takes to fall silent; the sound of the room is left to your organ or to **Added room reverb**. Swell expression and the reverb of the plugin are not reproduced. Encrypted Hauptwerk packages are not supported.

The complete browser application source is [MIDI_Organ_Studio_v052.html](MIDI_Organ_Studio_v052.html). The launcher injects the optional local ERM bank in memory, without changing the tracked source. All existing conversion and library utilities remain available.

### Verification and limitations

JavaScript syntax, audio-table and local HTTP/ERM loading tests pass, and the app has been started and played with simulated MIDI in headless Chromium. Physical MIDI, audio, macOS/Windows launcher execution and compatibility with older browser versions remain to be verified. No hardware ERM programming is implemented.

## Mac app (in development)

The folder `app` holds a version that needs no browser. It has the same interface in a window of its own, and a program in Rust behind it:

- **MIDI** goes straight to the Mac, in both directions. No permission is asked, and devices may be plugged in later.
- **Sampled organs, Eminent and Aeolus voices** are played by the program itself. It calculates the sound a little ahead, so a key is heard about 8 ms later. After two dropouts within a minute this grows by itself, up to about 30 ms. The page still loads and prepares the voices. **Response** under Volume and voicing shows the delay, the dropouts and how much of the processor the sound needs.
- The voicing editor and the pipe lab are still played by the page, as in a browser.

To build it on a Mac, install [Rust](https://rustup.rs) and the Xcode command line tools, and run `app/build-mac.sh`. Python 3 is still needed, for the downloads and the FLAC converter. The app is not signed by Apple, so at the first start click **Open Anyway** in System Settings under Privacy & Security. It keeps its own settings, apart from those of the browser.

## FLAC conversion on the command line

The app converts folders under **Utilities**. This separate script uses Python 3 and the `flac` command-line tool. On macOS, Homebrew can install these with `brew install python flac`.

```bash
python3 tools/convert_flac.py "/path/to/organ" "/path/to/new FLAC copy"
```

It creates a separate copy, preserves forward WAV loop points and release markers in `Organ-Studio-FLAC-loops.json`, and leaves originals untouched. Files are encoded in parallel on all CPU cores; use `--jobs N` to limit this. A failed or cancelled run removes its incomplete copy. WAV files whose only loops are not forward loops are kept as WAV. Verify playback before removing originals. The macOS helper is in `tools/Convert Organ to FLAC.command`.

## Tests

```bash
python3 -m unittest discover -s tests
```

The FLAC and audio tests are skipped if `flac`, `ffmpeg` or Node.js is not installed.

## Eminent register library

Download [Register.zip](https://www.eminent-orgeln.de/upload/downloads/Register.zip), listed on [Eminent’s downloads page](https://www.eminent-orgeln.de/downloads.html) as **Register Download** under "Sonstige Downloads". The page describes over 700 registers for Maestro Tonalis. The repository does not contain those files.

Inspect a downloaded ZIP or extracted directory locally

```bash
python3 tools/erm_library.py --open
python3 tools/erm_library.py "$HOME/Downloads/Register.zip"
python3 tools/erm_library.py "$HOME/Downloads/Register.zip" --install
```

The helper counts distinct 8,204-byte ERM files by SHA-256 and copies them to the local MIDI Organ Studio library directory when requested. It can compare two local collections using `--compare /path/to/other.zip`. The current bundled collection has not been verified against Eminent’s complete download. The helper does not download files automatically. The v0.52 launcher accepts the original ZIP or an extracted library directory directly.

## Sampled pipe organs

- [Lars Palo’s free GrandOrgue sample sets](https://familjenpalo.se/vpo/download/) — includes license information for individual sets.
- [GrandOrgue sample-set catalogue](https://sourceforge.net/p/ourorgan/samplesets/Sample%20Sets/) — includes free sets and definitions for separately purchased samples. Check each entry’s requirements.
- [Piotr Grabowski’s sample sets](https://piotrgrabowski.pl/) — primarily Hauptwerk, with some GrandOrgue versions. Check the format of each set before downloading.

Use unencrypted GrandOrgue `.organ` definitions with their matching sample files. Studio does not support encrypted Hauptwerk packages.

## Data and rights

Copyright © 2026–2027 Markus Biehl. See [COPYRIGHT](COPYRIGHT) for the parts that follow the work of others.

**Credits** at the bottom of every screen lists only the work that the app itself builds on. It contains no voices, recordings or organ files of others; the **Downloads** tab credits those.

Keep organ recordings, manufacturer voices and third-party sample sets outside this repository unless their licenses permit redistribution. This repository is public.
