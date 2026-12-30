import struct
import tempfile
import unittest
import wave
from pathlib import Path

from tools.convert_flac import wav_info


class WavInfoTests(unittest.TestCase):
    def test_pcm_without_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "note.wav"
            with wave.open(str(path), "wb") as wav:
                wav.setparams((1, 2, 44100, 0, "NONE", "not compressed"))
                wav.writeframes(bytes(2000))
            self.assertIsNone(wav_info(path))

    def test_forward_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "note.wav"
            with wave.open(str(path), "wb") as wav:
                wav.setparams((1, 2, 1000, 0, "NONE", "not compressed"))
                wav.writeframes(bytes(2000))
            raw = bytearray(path.read_bytes())
            smpl = bytearray(60)
            struct.pack_into("<I", smpl, 28, 1)
            struct.pack_into("<III", smpl, 40, 0, 100, 799)
            raw.extend(b"smpl" + struct.pack("<I", len(smpl)) + smpl)
            struct.pack_into("<I", raw, 4, len(raw) - 8)
            path.write_bytes(raw)
            self.assertEqual(wav_info(path), {"start": 0.1, "end": 0.8})


if __name__ == "__main__":
    unittest.main()
