"""Проверки выбора клиента без запуска 1С и чтения установленных платформ."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class PlatformPolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Импорт u1c_headless подменяет subprocess. Не менять окружение других тестов.
        with patch.object(subprocess, "run", subprocess.run), \
                patch.object(subprocess, "Popen", subprocess.Popen), \
                patch.object(sys, "path", [str(ROOT / "gtk_port"), str(ROOT), *sys.path]):
            import updater1c_gtk
        cls.gtk = updater1c_gtk

    def setUp(self):
        temp = ROOT / ".backups/temp"
        temp.mkdir(mode=0o700, parents=True, exist_ok=True)
        workspace = tempfile.TemporaryDirectory(dir=temp, prefix="platform-")
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name) / "Платформы 1С"
        self.settings = {"platform_root": str(self.root)}
        self.file = {"kind": "file", "connect": str(self.root / "Моя база")}

    def add(self, version, binary="1cv8"):
        path = self.root / "x86_64" / version / binary
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 1\n")
        path.chmod(0o700)
        return str(path)

    def choose(self, rule="8.*", mode="ENTERPRISE", **fields):
        base = dict(self.file, platform_version=rule, **fields)
        return self.gtk.select_platform_exe_for_base(base, self.settings, mode)

    def test_file_auto_skips_newer_thin_only_83(self):
        full = self.add("8.3.27.2214")
        self.add("8.3.27.2490", "1cv8c")
        for rule in ("8.*", "8.3", "8.3.*", ""):
            with self.subTest(rule=rule):
                self.assertEqual(self.choose(rule), full)

    def test_file_auto_both_branches_and_numeric_sort(self):
        old = self.add("8.3.27.9999")
        self.add("8.5.1.99")
        full = self.add("8.5.1.100")
        self.add("8.5.1.101", "1cv8c")
        self.assertEqual(self.choose("8.3.*"), old)
        for rule in ("", "8.*", "8.5", "8.5.*", "8.5.1.100"):
            with self.subTest(rule=rule):
                self.assertEqual(self.choose(rule, client_mode="auto"), full)

    def test_only_85_and_no_fallback_to_another_branch(self):
        full = self.add("8.5.1.100")
        self.assertEqual(self.choose(), full)
        self.assertFalse(self.choose("8.3.*"))
        self.assertFalse(self.choose("8.5.1.99"))

    def test_file_85_only_thin_cannot_fall_back_to_83(self):
        self.add("8.3.27.2214")
        thin = self.add("8.5.1.1644", "1cv8c")
        for rule in ("8.5.*", "8.5.1.1644"):
            with self.subTest(rule=rule):
                self.assertEqual(self.choose(rule, client_mode="thin"), thin)
                self.assertFalse(self.choose(rule))
                self.assertFalse(self.choose(rule, client_mode="thick"))

    def test_explicit_mode_must_not_silently_change(self):
        thin = self.add("8.3.27.2214", "1cv8c")
        full = self.add("8.5.1.1529")
        self.assertEqual(self.choose(client_mode="thick"), full)
        self.assertEqual(self.choose(client_mode="thin"), thin)
        self.assertFalse(self.choose("8.5.*", client_mode="thin"))
        self.assertFalse(self.choose("8.3.*", client_mode="thick"))

    def test_designer_and_web_require_different_components(self):
        thin = self.add("8.3.27.2490", "1cv8c")
        full = self.add("8.5.1.1529")
        web = dict(kind="web", connect="https://example.invalid/test")
        self.assertEqual(self.choose(mode="DESIGNER", client_mode="thin"), full)
        self.assertFalse(self.choose("8.3.*", mode="DESIGNER"))
        self.assertEqual(self.choose(**web), thin)
        self.assertFalse(self.choose("8.5.*", **web))
        self.assertFalse(self.choose(mode="DESIGNER", **web))

    def test_launcher_is_not_a_client(self):
        self.add("8.5.1.1599", "1cv8s")
        self.assertFalse(self.choose())
        self.assertFalse(self.choose(client_mode="thin"))
        self.assertFalse(self.choose(mode="DESIGNER"))

    def test_server_version_is_a_constraint(self):
        required = self.add("8.3.27.2214", "1cv8c")
        self.add("8.5.1.1644", "1cv8c")
        server = dict(kind="server", connect="test\\demo", client_mode="thin",
                      server_version="8.3.27.2214")
        self.assertEqual(self.choose(**server), required)
        self.assertFalse(self.choose("8.5.*", **server))

    def test_broken_symlink_and_non_executable_are_skipped(self):
        usable = self.add("8.3.27.2214")
        link = self.root / "x86_64" / "8.5.1.1599" / "1cv8"
        link.parent.mkdir()
        link.symlink_to(link.with_name("missing"))
        Path(self.add("8.5.1.1644")).chmod(0o600)
        self.assertEqual(self.choose(), usable)
        self.assertFalse(self.choose("8.5.*"))

    @unittest.skipUnless(shutil.which("cc") and shutil.which("ldd"),
                         "Для проверки зависимостей ELF нужны cc и ldd")
    def test_missing_shared_library_makes_a_newer_client_unusable(self):
        older = self.add("8.3.27.2214")
        newer = self.root / "x86_64" / "8.5.1.1644" / "1cv8"
        newer.parent.mkdir()
        library = self.root / "libu1c_fixture_missing.so"
        env = dict(os.environ, TMPDIR=str(self.root))
        subprocess.run(["cc", "-shared", "-fPIC", "-x", "c", "-", "-o", library],
                       input=b"int fixture(void){return 0;}", check=True, env=env)
        subprocess.run(["cc", "-x", "c", "-", "-L", self.root, "-lu1c_fixture_missing",
                        "-Wl,-rpath,$ORIGIN/../..", "-o", newer],
                       input=b"int fixture(void); int main(void){return fixture();}",
                       check=True, env=env)
        self.assertEqual(self.choose(), str(newer))
        library.unlink()
        self.assertEqual(self.choose(), older)
        self.assertFalse(self.choose("8.5.1.1644"))

    def test_missing_exact_version_reports_requested_and_installed(self):
        self.add("8.3.27.2214")
        base = dict(self.file, platform_version="8.5.1.1644")
        with self.assertRaises(RuntimeError) as raised:
            self.gtk.build_1c_args(base, self.settings, "ENTERPRISE")
        self.assertIn("8.5.1.1644", str(raised.exception))
        self.assertIn("8.3.27.2214", str(raised.exception))

    def test_gui_and_batch_preserve_explicit_choice_and_path(self):
        full = self.add("8.3.27.2214")
        self.add("8.3.27.2490", "1cv8c")
        base = dict(self.file, platform_version="8.3.*", client_mode="thick")
        window = SimpleNamespace(
            settings=self.settings, selected_base_values=lambda: base,
            selected_base_config=lambda vals: base,
            get_launch_credentials_for_selected_base=lambda base: ("", ""),
        )
        main = self.gtk.MainWindow
        window.resolve_1c_executable = main.resolve_1c_executable.__get__(window)
        expected = [full, "ENTERPRISE", "/F" + base["connect"]]
        with self.subTest(entry="GTK"):
            self.assertEqual(main.build_1c_launch_args(window), expected)
        with self.subTest(entry="batch"):
            self.assertEqual(self.gtk.build_1c_args(base, self.settings, "ENTERPRISE"), expected)
