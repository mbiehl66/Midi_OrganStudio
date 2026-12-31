import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import launch


class DeploymentTests(unittest.TestCase):
    def test_no_library(self):
        page = launch.render_app([]).decode("utf-8")
        self.assertEqual(json.loads(launch.BANK.search(page)[2]), [])
        self.assertIn("No ERM library installed", page)

    def test_local_zip(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Register.zip"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("Register/Test/Flute8.erm", bytes(8204))
                z.writestr("Register/Test/Invalid.erm", b"bad")
            bank = launch.load_bank(path)
            self.assertEqual(len(bank), 1)
            self.assertEqual(bank[0]["path"], "Test/Flute8.erm")
            self.assertEqual(json.loads(launch.BANK.search(launch.render_app(bank).decode())[2]), bank)

    def test_out_of_range_voice_is_skipped(self):
        with tempfile.TemporaryDirectory() as temp:
            for name, offset in (("Good.erm", 0), ("High.erm", 5), ("LastRow.erm", 8195)):
                raw = bytearray(8204)
                raw[offset] = 1
                (Path(temp) / name).write_bytes(raw)
            self.assertEqual([v["path"] for v in launch.load_bank(Path(temp))], ["Local/Good.erm"])


if __name__ == "__main__":
    unittest.main()
