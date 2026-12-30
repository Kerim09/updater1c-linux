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

    def component(self, path):
        # Скрипт с правом исполнения не доказывает комплектность. Используем
        # маленький штатный ELF с меткой сборки и реальный системный загрузчик.
        path.write_bytes(Path("/usr/bin/true").read_bytes() +
                         b"\0" + path.parent.name.encode() + b"\0")
        path.chmod(0o700)
        return path

    def add(self, version, binary="1cv8", *, local=False, root=None):
        path = (root or self.root) / "x86_64" / version / binary
        path.parent.mkdir(parents=True, exist_ok=True)
        components = {
            "1cv8": "frntend mngcore dsgncmd dsgnfrm config mngdsgn",
            "1cv8c": "mngcln mngcore",
        }.get(binary, "")
        if local or binary == "1cv8":
            components += " vrsbase backend filedb rclient mngbase"
        for module in components.split():
            self.component(path.with_name(module + ".so"))
        return str(self.component(path))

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
                # Тонкий сетевой клиент без файловых компонентов здесь неприменим.
                self.assertFalse(self.choose(rule, client_mode="thin"))
                self.assertEqual(self.choose(rule, kind="server", connect="test\\demo",
                                             client_mode="thin"), thin)
                self.assertFalse(self.choose(rule))
                self.assertFalse(self.choose(rule, client_mode="thick"))

    def test_explicit_mode_must_not_silently_change(self):
        thin = self.add("8.3.27.2214", "1cv8c", local=True)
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
        self.add("8.5.1.1644")
        library = self.root / "libu1c_fixture_missing.so"
        env = dict(os.environ, TMPDIR=str(self.root))
        subprocess.run(["cc", "-shared", "-fPIC", "-x", "c", "-", "-o", library],
                       input=b"int fixture(void){return 0;}", check=True, env=env)
        subprocess.run(["cc", "-x", "c", "-", "-L", self.root, "-lu1c_fixture_missing",
                        "-Wl,-rpath,$ORIGIN/../..", "-o", newer],
                       input=b"int fixture(void); int main(void){return fixture();}",
                       check=True, env=env)
        with newer.open("ab") as stream:
            stream.write(b"\x008.5.1.1644\x00")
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
        expected = [full, "ENTERPRISE", "/F" + base["connect"],
                    "/AppAutoCheckVersion-", "/AppAutoInstallLastVersion-"]
        with self.subTest(entry="GTK"):
            self.assertEqual(main.build_1c_launch_args(window), expected)
        with self.subTest(entry="batch"):
            self.assertEqual(self.gtk.build_1c_args(base, self.settings, "ENTERPRISE"), expected)

    def test_file_thin_and_designer_use_older_complete_installation(self):
        full = self.add("8.3.27.2214")
        local = self.add("8.3.27.2214", "1cv8c")
        remote = self.add("8.3.27.2490", "1cv8c")
        newer = self.add("8.5.1.1529", "1cv8c")
        server = dict(kind="server", connect="test\\demo", client_mode="thin", App="ThinClient")
        for mask in ("8.3.*", "8.3.27.*", "8.*"):
            self.assertEqual(self.choose(mask), full)
            self.assertEqual(self.choose(mask, client_mode="thin", platform_path=newer), local)
            self.assertEqual(self.choose(mask, "DESIGNER", client_mode="thin"), full)
            self.assertEqual(self.choose(mask, "DESIGNER", **server), full)
        self.assertEqual(self.choose("8.3.*", **server), remote)
        self.assertEqual(self.choose(**server), newer)
        self.assertFalse(self.choose(mode="DESIGNER", server_version="8.3.27.2490", **server))
        self.assertFalse(self.choose(min_platform_version="8.5.1.100"))
        self.assertFalse(self.choose(max_platform_version="8.3.27.2213"))
        self.assertFalse(self.choose(supports_thick=False))

    def test_exact_thin_cannot_launch_local_or_designer_and_no_process(self):
        thin = self.add("8.3.27.2490", "1cv8c")
        self.assertFalse(self.choose())
        self.assertFalse(self.choose(mode="DESIGNER"))
        self.add("8.3.27.2214")
        for client in ("auto", "thin"):
            for mode in ("ENTERPRISE", "DESIGNER"):
                base = dict(self.file, platform_version="8.3.27.2490", client_mode=client,
                            platform_exe=thin)
                with self.assertRaisesRegex(RuntimeError, "8.3.27.2490.*тонкий клиент"):
                    self.gtk.build_1c_args(base, self.settings, mode)
                win = SimpleNamespace(settings=self.settings, _append_log_safe=lambda *_: None)
                with self.assertRaises(RuntimeError):
                    self.gtk.MainWindow.find_1c_executable_for_create(win, base)

    def test_same_version_in_two_roots_never_combines_components(self):
        other = self.root / "mirror"
        self.settings["platform_roots"] = [str(other)]
        build = "8.3.27.2214"
        first = Path(self.add(build))
        second = Path(self.add(build, root=other))
        first.with_name("vrsbase.so").unlink()
        self.assertEqual(self.choose(build, platform_path=str(first)), str(second))
        second.with_name("filedb.so").unlink()
        self.assertFalse(self.choose())
        self.assertFalse(self.gtk.find_platforms(self.settings))

    def test_cache_rechecks_components_versions_links_and_permissions(self):
        from core.onec_platforms import inspect_installation, refresh
        old = self.add("8.3.27.2214")
        full = self.add("8.5.1.1529")
        thin = self.add("8.5.1.1529", "1cv8c")
        folder = Path(full).parent
        self.assertEqual(self.choose(), full)
        self.assertEqual(self.choose(mode="DESIGNER"), full)
        self.assertEqual(self.choose(client_mode="thin"), thin)
        for name in ("frntend.so", "vrsbase.so", "backend.so", "filedb.so", "config.so"):
            with self.subTest(module=name):
                file = folder / name
                file.unlink()
                self.assertEqual(self.choose(mode="DESIGNER"), old)
                self.assertEqual(self.choose(), full if name == "config.so" else old)
                self.assertEqual(self.choose(kind="server", connect="host\\db"), thin)
                self.assertEqual(inspect_installation(folder).maintenance.state, "INCOMPLETE")
                self.component(file)
                self.assertEqual(self.choose(mode="DESIGNER"), full)
        f = folder / "vrsbase.so"
        f.unlink()
        f.symlink_to(Path(old).with_name(f.name))
        self.assertEqual(self.choose(), old)
        self.assertEqual(inspect_installation(folder).full.state, "BROKEN")
        f.unlink()
        f.write_bytes(Path(old).read_bytes())
        self.assertEqual(inspect_installation(folder).full.state, "UNKNOWN")
        self.component(f)
        self.assertEqual(self.choose(), full)
        Path(full).chmod(0o600)
        self.assertEqual(self.choose(), old)
        refresh()
        self.assertEqual(self.choose(), old)

    def test_foreign_elf_scripts_and_empty_folders(self):
        path = Path(self.add("8.5.1.1529"))
        (path.parent.parent / "8.5.1.2000").mkdir()
        elf = bytearray(path.read_bytes())
        elf[18:20] = b"\xff\xff"
        path.write_bytes(elf)
        self.assertFalse(self.choose())
        path.write_text("#!/bin/sh\nexit 0\n")
        self.assertFalse(self.gtk.find_platform_version_dirs(self.settings))
        self.assertFalse(self.gtk.platform_candidate_versions("8.*", self.settings))

    def test_diagnostics_and_startup_options(self):
        exe = self.add("8.3.27.2214")
        self.add("8.5.1.1644", "1cv8c")
        messages = []
        base = dict(self.file, platform_version="8.*", launch_parameters="/Lru /AppAutoCheckVersion-")
        cmd = self.gtk.build_1c_args(base, self.settings, "ENTERPRISE", messages.append)
        self.assertEqual(cmd[0], exe)
        self.assertEqual(cmd.count("/AppAutoCheckVersion-"), 1)
        self.assertIn("/Lru", cmd)
        self.assertIn("8.5.1.1644", messages[0])
        self.assertNotIn(base["connect"], messages[0])
        for option in ("/AppAutoCheckMode", "/AppAutoCheckVersion+", "/AppAutoInstallLastVersion+",
                       "/Version 8.5", "/V8.5", "/AppArch x86", "/Sother", "/F/test", "/WS http://test"):
            with self.subTest(option=option), self.assertRaises(ValueError):
                self.gtk.build_1c_args(dict(base, launch_parameters=option), self.settings, "DESIGNER")

    @unittest.skipUnless(shutil.which("cc"), "Нужен компилятор для зависимости модуля")
    def test_missing_dependency_of_dynamically_loaded_library(self):
        old = self.add("8.3.27.2214")
        full = self.add("8.5.1.1529")
        module = Path(full).with_name("vrsbase.so")
        dependency = module.with_name("libfixture_private.so")
        env = dict(os.environ, TMPDIR=str(self.root))
        for path, code, flags in (
            (dependency, b"int fixture(void){return 1;}", []),
            (module, b'int fixture(void); int check(void){return fixture();}'
                     b' const char version[]="8.5.1.1529";',
             ["-L", module.parent, "-lfixture_private", "-Wl,-rpath,$ORIGIN"]),
        ):
            subprocess.run(["cc", "-shared", "-fPIC", "-x", "c", "-", *flags, "-o", path],
                           input=code, check=True, env=env)
        self.assertEqual(self.choose(), full)
        dependency.unlink()
        self.assertEqual(self.choose(), old)
        with self.assertRaisesRegex(RuntimeError, "vrsbase.so"):
            self.gtk.build_1c_args(dict(self.file, platform_version="8.5.1.1529"),
                                   self.settings, "ENTERPRISE")

    def test_designer_cannot_be_redirected_by_client_symlink(self):
        folder = Path(self.add("8.5.1.1529")).parent
        thin = self.add(folder.name, "1cv8c")
        (folder / "1cv8").unlink()
        (folder / "1cv8").symlink_to("1cv8c")
        self.assertFalse(self.choose())
        self.assertFalse(self.choose(mode="DESIGNER"))
        self.assertEqual(self.choose(client_mode="thin"), thin)

    def test_backup_restore_and_batch_require_designer(self):
        with patch.object(sys, "path", [str(ROOT / "gtk_port"), *sys.path]):
            import updater1c_backup_plugin as backup
            import updater1c_restore_plugin as restore
        build = "8.3.27.2214"
        full = self.add(build)
        self.add("8.3.27.2490", "1cv8c")
        base = dict(kind="server", connect="host\\db", client_mode="thin",
                    platform_version="8.3.*", _settings=self.settings)
        window = SimpleNamespace(settings=self.settings)
        for plugin in (backup, restore):
            with patch.object(plugin, "_G", vars(self.gtk)):
                self.assertEqual(plugin._find_1c_exe(base), full)
        Path(full).with_name("config.so").unlink()
        for plugin in (backup, restore):
            with patch.object(plugin, "_G", vars(self.gtk)), self.assertRaisesRegex(RuntimeError, "Конфигуратора"):
                plugin._find_1c_exe(base)
        for option in ("/DumpCfg", "/LoadCfg", "/DumpIB", "/RestoreIB", "/UpdateCfg", "/UpdateDBCfg"):
            with self.subTest(option=option), self.assertRaisesRegex(RuntimeError, "Конфигуратора"):
                self.gtk.MainWindow.run_1c_update_batch(window, lambda *_: None, base,
                                                       "DESIGNER", [option], 5, hidden_xvfb=True)

    def test_file_and_server_capabilities_are_independent(self):
        thin = self.add("8.5.1.1644", "1cv8c")
        settings = dict(self.settings, one_c_start=thin, selected_platform=thin)
        local = dict(self.file, client_mode="thin", platform_exe=thin)
        self.assertFalse(self.gtk.select_platform_exe_for_base(local, settings, "ENTERPRISE"))
        server = dict(local, kind="server", connect='Srvr="host";Ref="db";')
        self.assertEqual(self.gtk.select_platform_exe_for_base(server, settings, "ENTERPRISE"), thin)
        self.assertFalse(self.gtk.select_platform_exe_for_base(server, settings, "DESIGNER"))
        self.assertFalse(self.gtk.select_platform_exe_for_base(dict(server, supports_thin=False),
                                                              settings, "ENTERPRISE"))
