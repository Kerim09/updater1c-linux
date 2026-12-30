"""Согласованность текущей версии без ограничений на историю изменений."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Metadata(unittest.TestCase):
    def test_current_version(self):
        def read(path):
            return (ROOT / path).read_text(encoding="utf-8")

        version = read("VERSION").strip()
        self.assertRegex(version, r"^\d+\.\d+\.\d+(?:-[a-z]+\.\d+)?$")
        notes = f"RELEASE_NOTES_v{version}.md"
        self.assertEqual(read(notes).splitlines()[0], "# Updater1C Linux " + version)
        manifest = read("PROJECT_MANIFEST.txt").splitlines()
        self.assertEqual(manifest[1], "Текущий релиз: " + version)
        self.assertIn(notes, manifest[5:])
        current = next(x for x in read("CHANGELOG.md").splitlines() if x.startswith("## "))
        self.assertEqual(current.split()[1], version)
        readme = read("README.md")
        self.assertIn(f"**{version}**", readme.splitlines()[2])
        self.assertIn(notes, readme)
        self.assertIn(f"updater1c-linux-{version}.run", readme)
        desktop = read("packaging/linux/io.github.kerim.updater1clinux.desktop").splitlines()
        self.assertEqual([x for x in desktop if x.startswith("X-Updater1C-Version=")],
                         ["X-Updater1C-Version=" + version])
        self.assertIn("# Updater1C Linux {version}", read("make_updater1c_gtk_installer.sh"))
        self.assertIn("APP_VERSION = read_application_version()", read("gtk_port/updater1c_gtk.py"))
