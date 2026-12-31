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

    def test_system_backup_only_on_change(self):
        store = self.root / "var/backups/updater1c-linux"
        self.assertEqual(installer.transact(self.root, None, self.files), "")
        self.assertFalse(list(store.iterdir()))
        self.assertEqual(store.stat().st_mode & 0o777, 0o700)
        other = dict(self.files)
        other[installer.APP+"VERSION"] = b"1.2.27", 0o644
        point = installer.transact(self.root, None, other)
        self.assertTrue(point)
        self.assertFalse(installer.transact(self.root, None, other))
        installer.transact(self.root, None, other, point)
        self.assertEqual((self.app/"VERSION").read_bytes(), self.files[installer.APP+"VERSION"][0])
        self.assertEqual(point, installer.transact(self.root, None, other))
        self.assertEqual(len(list(store.iterdir())), 1)

    def test_interrupt_and_no_space(self):
        from types import SimpleNamespace
        with patch("shutil.disk_usage", return_value=SimpleNamespace(free=1)), self.assertRaises(OSError):
            installer.transact(self.root, None, self.files)
        self.assertFalse(self.app.exists())

        def stop():
            raise InterruptedError()
        with self.assertRaises(InterruptedError):
            installer.transact(self.root, None, self.files, check=stop)
        self.assertFalse(self.app.exists())

    def test_system_storage_symlink(self):
        (self.root/"var").symlink_to(self.project)
        with self.assertRaises(OSError):
            installer.transact(self.root, None, self.files)
        self.assertFalse(self.app.exists())

    def test_payload_damage(self):
        with self.assertRaisesRegex(ValueError, "Повреждён"):
            installer.load_payload(b"bad", "0"*64)

    def test_icon(self):
        icon = Path(__file__).resolve().parents[1]/"assets/updater1c.png"
        self.assertEqual(installer.sha(icon.read_bytes()),
                         "eaab4f3e0c421305dc0c9689158ce6392e764fea4f8c1d7f36e27890d0a52348")

    def test_semver(self):
        versions = ["1.2.9", "1.2.27-test.10", "1.2.27-rc.1", "1.2.27", "1.2.100"]
        self.assertEqual(sorted(reversed(versions), key=installer.version_key), versions)

    def test_unprivileged_and_cancel(self):
        import subprocess
        import installer_gui as ui
        with patch.object(installer, "load_payload", return_value=self.files), \
                patch.object(sys, "argv", ["test.run"]), patch("os.geteuid", return_value=1000), \
                self.assertRaises(PermissionError):
            installer.install(b"", "")
        with patch.dict(vars(ui), dict(Path=Path, PYTHON=installer.PYTHON, sys=sys,
                                      WORKER="test", subprocess=subprocess)), \
                patch.object(Path, "is_file", return_value=True), \
                patch("subprocess.run", return_value=subprocess.CompletedProcess([],126)), \
                self.assertRaisesRegex(RuntimeError, "Авторизация отменена"):
            ui.execute(b"test", True)

    def test_downgrade_and_changed_file(self):
        installer.transact(self.root, None, self.files)
        with self.assertRaisesRegex(ValueError, "новая версия"):
            installer.transact(self.root, None, self.files, target_version="1.2.7")
        (self.app/"core/demo.py").write_text("local")
        with self.assertRaisesRegex(ValueError, "изменён"):
            installer.transact(self.root, None, self.files, remove=True, target_version="1.2.27")
        self.assertEqual((self.app/"core/demo.py").read_text(), "local")
