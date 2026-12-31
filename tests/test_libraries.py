import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "tools"


def run(tool, *args):
    return subprocess.run([sys.executable, str(TOOLS / tool), *map(str, args)],
                          capture_output=True, text=True)


class LibraryToolTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_erm_install_is_repeatable_and_keeps_name_clashes(self):
        archive, dest = self.tmp / "voices.zip", self.tmp / "library"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("one/Flute.erm", b"a" * 8204)
            z.writestr("two/Flute.erm", b"b" * 8204)
            z.writestr("short.erm", b"c")
        for _ in range(2):
            result = run("erm_library.py", archive, "--install", "--destination", dest)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual({p.read_bytes() for p in dest.iterdir()}, {b"a" * 8204, b"b" * 8204})
            self.assertEqual(len(list(dest.iterdir())), 2)
        (dest / "Flute.erm").rename(dest / "Renamed.erm")
        run("erm_library.py", archive, "--install", "--destination", dest)
        self.assertEqual(len(list(dest.iterdir())), 2)

    def test_import_removes_only_the_voice_bank(self):
        archive, dest = self.tmp / "release.zip", self.tmp / "mac"
        root = "Eminent Organ Studio.app/Contents/"
        page = '<p>é</p><script id="libraryData">{}</script><script>run("\\1")</script>'
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(root + "Resources/Eminent_Organ_Studio_v048.html",
                       page.format(json.dumps(["secret"])))
            z.writestr(root + "MacOS/OrganLauncher", "#!/bin/sh\n")
            z.writestr(root + "Resources/private.erm", "x")
        result = run("import_v048.py", archive, dest)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((dest / root / "Resources/Eminent_Organ_Studio_v048.html").read_text("utf-8"),
                         page.format("[]"))
        self.assertTrue((dest / root / "MacOS/OrganLauncher").stat().st_mode & 0o100)
        self.assertFalse((dest / root / "Resources/private.erm").exists())

    def test_bad_archive_reports_a_short_error(self):
        bad = self.tmp / "bad.zip"
        bad.write_bytes(b"not a zip")
        for tool, args in (("erm_library.py", [bad]), ("import_v048.py", [bad, self.tmp / "out"])):
            result = run(tool, *args)
            self.assertEqual(result.returncode, 1)
            self.assertTrue(result.stderr.startswith("Stopped:"), result.stderr)


if __name__ == "__main__":
    unittest.main()
