# MIDI Organ Studio

Browser-based virtual organ and MIDI performance studio for the Eminent organ.

## Application

The v0.48 release supports ERM synthesis, physical-organ MIDI playback, GrandOrgue sample sets, WAV and FLAC loading, stop arrangement and couplers. The Mac launcher starts a local server and opens the studio in Firefox or Chromium.

## Source status

The application source and Mac launcher are pending import from the v0.48 release archive. The bundled manufacturer voice library should remain local until redistribution rights are established.

## FLAC conversion

The converter uses Python 3 and the `flac` command-line tool. It creates a separate copy of an organ folder, preserves forward WAV loop points in `Eminent-FLAC-loops.json`, and leaves the originals untouched. Verify playback before removing any originals.

## Data and rights

Keep organ recordings, manufacturer voices and third-party sample sets outside this repository unless their licenses permit redistribution.
