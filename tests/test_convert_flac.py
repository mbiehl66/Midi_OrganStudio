import json
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from tools import convert_flac
from tools.convert_flac import convert, wav_info


def write_wav(path, loops=(), sample=0):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 1000, 0, "NONE", "not compressed"))
        wav.writeframes(struct.pack("<h", sample) * 1000)
    if loops:
        raw = bytearray(path.read_bytes())
        smpl = bytearray(36)
        struct.pack_into("<I", smpl, 28, len(loops))
        for kind, start, end in loops:
            smpl += struct.pack("<6I", 0, kind, start, end, 0, 0)
        raw += b"smpl" + struct.pack("<I", len(smpl)) + smpl
        struct.pack_into("<I", raw, 4, len(raw) - 8)
        path.write_bytes(raw)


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

    def test_forward_loop_after_other_loop_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "note.wav"
            write_wav(path, [(1, 0, 50), (0, 100, 799)])
            self.assertEqual(wav_info(path), {"start": 0.1, "end": 0.8})

    def test_only_unsupported_loops_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "note.wav"
            write_wav(path, [(1, 100, 799)])
            with self.assertRaises(ValueError):
                wav_info(path)


@unittest.skipUnless(shutil.which("flac"), "flac is not installed")
class ConvertTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src, self.dst = Path(tmp.name) / "src", Path(tmp.name) / "dst"
        (self.src / "stop").mkdir(parents=True)

    def test_tree_is_lossless_with_loops_and_other_files(self):
        for i in range(8):
            write_wav(self.src / "stop" / f"{i}.wav", [(0, i, 799)], sample=i)
        (self.src / "test.organ").write_text("[Organ]")
        self.assertEqual(convert(self.src, self.dst), (8, 0))
        self.assertEqual((self.dst / "test.organ").read_text(), "[Organ]")
        loops = json.loads((self.dst / convert_flac.MANIFEST).read_text())["loops"]
        for i in range(8):
            self.assertEqual(loops[f"stop/{i}.flac"], {"start": i / 1000, "end": 0.8})
            pcm = subprocess.run(
                ["flac", "-dcs", "--force-raw-format", "--endian=little", "--sign=signed",
                 str(self.dst / "stop" / f"{i}.flac")], check=True, capture_output=True).stdout
            self.assertEqual(pcm, struct.pack("<h", i) * 1000)

    def test_names_differing_only_in_case_both_survive(self):
        write_wav(self.src / "a.wav", sample=1)
        write_wav(self.src / "a.WAV", sample=2)
        if len(list(self.src.glob("a.*"))) < 2:
            self.skipTest("case-insensitive filesystem")
        self.assertEqual(convert(self.src, self.dst), (1, 1))
        self.assertEqual({p.name for p in self.dst.glob("a.*")}, {"a.flac", "a.wav"})

    def test_unreadable_wav_is_kept(self):
        (self.src / "bad.wav").write_bytes(b"wvpk not a RIFF file")
        self.assertEqual(convert(self.src, self.dst), (0, 1))
        self.assertEqual((self.dst / "bad.wav").read_bytes(), b"wvpk not a RIFF file")

    def test_failed_run_removes_incomplete_copy(self):
        (self.src / "test.organ").write_text("[Organ]")
        with mock.patch.object(convert_flac.shutil, "copy2", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                convert(self.src, self.dst)
        self.assertFalse(self.dst.exists())
        self.assertTrue((self.src / "test.organ").exists())


if __name__ == "__main__":
    unittest.main()
