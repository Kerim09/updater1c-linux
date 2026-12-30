"""Install/rollback tests run without system privileges in a private prefix."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packaging" / "linux"))
import runtime_transaction as installer


class Transaction(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "opt").mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        self.files = {name: (b"new", 0o644) for name in installer.SYSTEM[:3]}
        self.files[installer.APP+"VERSION"] = (b"1.2.24-test.1\n", 0o644)
        self.files[installer.APP+"core/demo.py"] = (b"pass\n", 0o644)
        self.files[installer.SYSTEM[0]] = (b"new", 0o755)
        self.app = self.root / installer.APP

    def install(self):
        return installer.transact(self.root, self.project, self.files)

    def test_partial_first_install(self):
        with patch.object(installer, "verify", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.install()
        self.assertFalse(self.app.exists())
        self.assertFalse((self.root / "usr").exists())

    def test_upgrade_and_rollback(self):
        self.install()
        (self.app / "VERSION").write_text("1.2.23\n")
        legacy = self.root / installer.SYSTEM[3]
        legacy.symlink_to("updater1c-linux")
        unique = self.app / "local-note"
        unique.write_text("untouched")
        for path in installer.SYSTEM[:3]:
            (self.root / path).write_text("original")
            (self.root / path).chmod(0o640)
        with patch.object(installer, "verify", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.install()
        self.assertTrue(legacy.is_symlink())
        name = self.install()
        self.assertFalse(legacy.exists() or legacy.is_symlink())
        installer.transact(self.root, self.project, self.files, restore=name)
        self.assertEqual(legacy.readlink(), Path("updater1c-linux"))
        self.assertEqual((self.app / "VERSION").read_text(), "1.2.23\n")
        for path in installer.SYSTEM[:3]:
            self.assertEqual((self.root / path).read_text(), "original")
            self.assertEqual((self.root / path).stat().st_mode & 0o777, 0o640)
        self.assertEqual(unique.read_text(), "untouched")

    def test_links_and_failed_backup(self):
        (self.project / ".backups").symlink_to(self.root)
        with self.assertRaises(OSError):
            self.install()
        self.assertFalse(self.app.exists())
        (self.project / ".backups").unlink()
        (self.root / "usr").symlink_to(self.project)
        with self.assertRaises(OSError):
            self.install()
        self.assertFalse(self.app.exists())

    def test_existing_installer_lock_and_foreign_desktop(self):
        import fcntl
        import os
        lock = os.open(self.root / "opt", installer.FLAGS)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.install()
        finally:
            os.close(lock)
        self.assertFalse(self.app.exists())
        extra = self.root / "usr/share/applications/updater1c-extra.desktop"
        extra.parent.mkdir(parents=True)
        extra.write_text("external")
        snap = self.install()
        installer.transact(self.root, self.project, self.files, restore=snap)
        self.assertEqual(extra.read_text(), "external")
        self.assertFalse(self.app.exists())
