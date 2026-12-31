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


if __name__ == "__main__":
    unittest.main()
