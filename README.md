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

It creates a separate copy, preserves forward WAV loop points in `Eminent-FLAC-loops.json`, and leaves originals untouched. Files are encoded in parallel on all CPU cores; use `--jobs N` to limit this. A failed or cancelled run removes its incomplete copy. WAV files whose only loops are not forward loops are kept as WAV. Verify playback before removing originals. The macOS helper is in `tools/Convert Organ to FLAC.command`.

## Tests

```bash
python3 -m unittest discover -s tests
```

## Eminent register library

Download the library directly from [Eminent’s downloads page](https://www.eminent-orgeln.de/downloads.html) under **Register Download**. The page describes over 700 registers for Maestro Tonalis. The repository does not contain those files.

Inspect a downloaded ZIP or extracted directory locally

```bash
python3 tools/erm_library.py --open
python3 tools/erm_library.py "$HOME/Downloads/Register.zip"
python3 tools/erm_library.py "$HOME/Downloads/Register.zip" --install
```

The helper counts distinct 8,204-byte ERM files by SHA-256 and copies them to the local MIDI Organ Studio library directory when requested. It can compare two local collections using `--compare /path/to/other.zip`. The current bundled collection has not been verified against Eminent’s complete download. The helper does not download files automatically. Studio integration remains pending with the application source import.

## Sampled pipe organs

- [Lars Palo’s free GrandOrgue sample sets](https://familjenpalo.se/vpo/download/) — includes license information for individual sets.
- [GrandOrgue sample-set catalogue](https://sourceforge.net/p/ourorgan/samplesets/Sample%20Sets/) — includes free sets and definitions for separately purchased samples. Check each entry’s requirements.
- [Piotr Grabowski’s sample sets](https://piotrgrabowski.pl/) — primarily Hauptwerk, with some GrandOrgue versions. Check the format of each set before downloading.

Use unencrypted GrandOrgue `.organ` definitions with their matching sample files. Studio does not support encrypted Hauptwerk packages.

## Data and rights

Keep organ recordings, manufacturer voices and third-party sample sets outside this repository unless their licenses permit redistribution. This repository is public.
