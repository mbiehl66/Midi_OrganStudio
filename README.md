# MIDI Organ Studio

Browser-based virtual organ and MIDI performance studio for the Eminent organ.

## Application

The v0.48 release supports ERM synthesis, physical-organ MIDI playback, GrandOrgue sample sets, WAV and FLAC loading, stop arrangement and couplers. The Mac launcher starts a local server and opens the studio in Firefox or Chromium.

## Source status

The browser application and Mac launcher have not yet been committed. The workspace used to extract the release is unavailable. A local staging utility is provided below. The bundled manufacturer voice library should remain local until redistribution rights are established.

## Stage the v0.48 application

Download the v0.48 release ZIP from your ChatGPT Library. From the repository root run

```bash
python3 tools/import_v048.py "$HOME/Downloads/Eminent_Organ_Studio_Mac_Launcher_v048.zip" mac
```

The destination must not exist. The utility stages the Mac app and removes the embedded voice bank from its HTML. Review the staged files for other private or third-party material and test startup with local ERM voices before committing. The staging utility has not yet been tested against the archive in this repository.

## FLAC conversion

The converter uses Python 3 and the `flac` command-line tool. On macOS, Homebrew can install these with `brew install python flac`.

```bash
python3 tools/convert_flac.py "/path/to/organ" "/path/to/new FLAC copy"
```

It creates a separate copy, preserves forward WAV loop points in `Eminent-FLAC-loops.json`, and leaves originals untouched. Verify playback before removing originals. The macOS helper is in `tools/Convert Organ to FLAC.command`.

## Tests

```bash
python3 -m unittest discover -s tests
```

## Data and rights

Keep organ recordings, manufacturer voices and third-party sample sets outside this repository unless their licenses permit redistribution. This repository is public.
