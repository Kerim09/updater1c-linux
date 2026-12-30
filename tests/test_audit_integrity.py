"""Private offline checks for the list transaction and distribution files."""
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from test_v8i_roundtrip import Profile, sync
import updater1c_gtk as gtk
import u1c_credentials_session as credentials
from core import onec_download_client as files


class Transaction(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.path = home / "ibases.v8i"
        self.path.write_bytes(b'\xef\xbb\xbf[Example]\r\nConnect=File="/not-mounted";\r\nID=123\r\nVersion=8.*\r\n')
        self.w = Profile(self.path)
        self.w.save_config_safe = self.save
        sync._reconcile_from_v8i(self.w, automatic=True)

    def save(self):
        self.w.config["bases"] = self.w.bases
        gtk.save_json(self.w.config_path, self.w.config)
        return True

    def test_interrupted_after_rename(self):
        before = self.w.bases
        after = [dict(before[0], platform_version="8.5.*")]
        with patch.object(self.w, "save_config_safe", side_effect=[True, False]) as store:
            store.side_effect = lambda: self.save() if store.call_count == 1 else False
            with self.assertRaises(OSError):
                sync.commit_base_changes(self.w, after)
        config = json.loads(self.w.config_path.read_bytes())
        self.assertTrue(sync.recover_pending(config))
        self.assertEqual(config["bases"][0]["platform_version"], "8.5.*")
        self.assertFalse(sync.recover_pending(config))

    def test_failure_before_rename(self):
        raw = self.path.read_bytes()
        with patch.object(sync, "_write_document", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                sync.commit_base_changes(self.w, [dict(self.w.bases[0], name="New")])
        config = json.loads(self.w.config_path.read_bytes())
        self.assertTrue(sync.recover_pending(config))
        self.assertEqual(config["bases"][0]["name"], "Example")
        self.assertEqual(self.path.read_bytes(), raw)

    def test_duplicate_profile_cannot_use_another_secret(self):
        first = dict(kind="file", connect="/offline", _v8i_id="123")
        second = dict(first, _v8i_id="234")
        self.assertNotEqual(credentials._stable_base_secret_id(first),
                            credentials._stable_base_secret_id(second))

    def test_shared_source_not_rewritten(self):
        raw = self.path.read_bytes()
        before = [dict(self.w.bases[0], _source_v8i=str(self.path.with_name("shared.v8i")))]
        with self.assertRaises(ValueError):
            sync._sync_delta(self.w, before, [dict(before[0], name="New")])
        self.assertEqual(self.path.read_bytes(), raw)

    def test_unknown_folder_and_generation_are_not_products(self):
        for name in ("hrm", "AccountingCORP", "NewProduct", "HRM"):
            self.assertFalse(gtk.MainWindow.guess_update_program_name_from_metadata(
                None, "", "", name, "3.1.1.2"))
        self.assertFalse(gtk.MainWindow.guess_update_program_name_from_metadata(
            None, "БухгалтерияПредприятия", "", "Accounting", "2.0.1.1"))
        self.assertEqual(gtk.MainWindow.guess_update_program_name_from_metadata(
            None, "БухгалтерияПредприятияКОРП", "", "", "3.0.1.1"), "AccountingCorp")


class Response:
    def __init__(self, data, status=200, extra=0):
        self.status_code = status
        self.data = data
        self.headers = {"Content-Length": str(len(data) + extra)}

    def iter_content(self, chunk_size):
        yield self.data

    def close(self):
        pass


class Download(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name) / "update.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("a/1cv8.cfu", b"sample")
        self.data = buf.getvalue()

    def test_http_and_interruption(self):
        for status in (401, 403, 404, 429, 500, 503):
            with self.subTest(status=status), self.assertRaisesRegex(RuntimeError, str(status)):
                files.save_verified(lambda: Response(b"", status), self.dest)
        for response in (Response(b"<!DOCTYPE html>"), Response(self.data, extra=10),
                         Response(self.data[:-8]), Response(b"\0"*500)):
            with self.assertRaises(RuntimeError):
                files.save_verified(lambda: response, self.dest)
        with self.assertRaises(RuntimeError):
            files.save_verified(lambda: Response(self.data), self.dest, cancelled=lambda: True)
        with patch("os.replace", side_effect=OSError(28, "ENOSPC")), self.assertRaises(OSError):
            files.save_verified(lambda: Response(self.data), self.dest)
        self.assertEqual(list(self.dest.parent.iterdir()), [])

    def test_retry_and_checksum(self):
        with self.assertRaises(RuntimeError):
            files.save_verified(lambda: Response(self.data), self.dest, expected="0"*64)
        attempts = iter([Response(b"", 503), Response(self.data)])
        result = files.save_verified(lambda: next(attempts), self.dest,
                                     expected=hashlib.sha256(self.data).hexdigest())
        self.assertEqual(result.read_bytes(), self.data)

    def test_traversal(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("../out", b"sample")
        with self.assertRaises(RuntimeError):
            files.save_verified(lambda: Response(buf.getvalue()), self.dest)
        for value in ("../out", "..", "/absolute", "a\\b"):
            with self.assertRaises(ValueError):
                gtk.update_item_filename({"fileName":value}, "")

class Safety(unittest.TestCase):
    def test_outage_preserves_reference(self):
        class Win:
            def _append_log(self, message):
                pass
        credentials.install(Win)
        w = object.__new__(Win)
        base = dict(password_secret_id="base:example", _local_id="a", password_saved=True)
        old = copy.deepcopy(base)
        with patch.object(credentials, "_secret_tool_lookup", return_value=""),                 patch.object(credentials, "_secret_tool_store", return_value=False),                 patch.object(credentials, "_secret_tool_clear", return_value=False),                 patch.object(credentials, "_python_keyring_clear", return_value=False):
            self.assertFalse(w.get_base_password(base))
            self.assertEqual(base, old)
            self.assertFalse(w.clear_base_password(base))
            self.assertEqual(base, old)
            self.assertFalse(w.set_base_password(base, "temporary"))
            self.assertEqual(base, old)

    def test_arguments_reject_credentials(self):
        with patch.object(gtk, "select_platform_exe_for_base", return_value="1cv8c"):
            for base in (dict(kind="web", connect="https://fixture@example.org/test"),
                         dict(kind="file", connect="/offline", launch_parameters="/P example"),
                         dict(kind="web", connect="https://example.org/test?token=x")):
                with self.assertRaises(ValueError):
                    gtk.build_1c_args(base, {}, "ENTERPRISE")

    def test_do_not_send_basic_to_unknown_subdomain(self):
        self.assertFalse(files.OneCDownloadSession._is_1c_host("https://unrelated.1c.ru/"))

    def test_transient_timeout(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "1cv8.cfu"
            with patch.object(files.OneCDownloadSession, "get",
                              side_effect=[TimeoutError(), Response(b"\x3c\xdd" + b"x"*2048)]) as fetch:
                files.save_verified(fetch, path)
                self.assertEqual(fetch.call_count, 2)

    def test_distinguish_platform_packages(self):
        def include(name, component):
            return gtk.platform_link_matches_filters(name, component, "Linux", True, False, False, False)
        self.assertTrue(include("Клиент Linux x86_64", "Клиент"))
        self.assertFalse(include("Тонкий клиент Linux x86_64", "Клиент"))
        self.assertFalse(include("Клиент Linux ARM64", "Клиент"))
        self.assertFalse(include("Сервер Linux x86_64", "Клиент"))
        self.assertFalse(include("Клиент Linux 64 контрольная сумма SHA256", "Клиент"))

    def test_common_list_setting_denies_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ibases.v8i"
            path.with_name("1cestart.cfg").write_text(f'CommonInfoBases="{path}"\n')
            with self.assertRaises(ValueError):
                sync._primary_path(Profile(path), create=True)
            self.assertFalse(path.exists())

    def test_local_template_edition_is_not_an_api_alias(self):
        label = gtk.TemplateSelectDialogGtk.product_group_name
        path = Path("AccountingCORP")
        self.assertIn("КОРП", label(None, path, "БухгалтерияПредприятияКОРП", "3.0.1.1")[0])
        self.assertIn("Неопознанный", label(None, path, "", "3.0.1.1")[0])
        self.assertIn("Неопознанный", label(None, path, "БухгалтерияПредприятия", "2.0.1.1")[0])
        for name in ("hrm", "AccountingCORP", "AccountingCorp", "AccountingBase"):
            with self.assertRaises(ValueError):
                gtk.config_project_nick(name)

    def test_selects_second_profile_by_identity(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        store = gtk.Gtk.TreeStore(bool, str, str, str, str, str, str, str, int)
        rows = [dict(name="Example", connect="/offline", _local_id=uid)
                for uid in ("primary", "secondary")]
        for index, row in enumerate(rows):
            store.append(None, [False, row["name"], "", "", "", row["connect"], "", "", index])
        tree = Mock()
        win = SimpleNamespace(base_store=store, base_tree=tree, bases=rows, is_group_iter=lambda it: False)
        self.assertTrue(gtk.MainWindow.select_base_by_name_connect(
            win, "Example", "/offline", "secondary"))
        self.assertEqual(str(tree.get_selection().select_path.call_args[0][0]), "1")

    def test_saving_preferences_cannot_forget_locked_its_password(self):
        class Win:
            def save_config_safe(self):
                return True
        credentials.install(Win)
        w = object.__new__(Win)
        w.config = {}
        w.settings = {"its_password_saved": True}
        with patch.object(credentials, "_secret_tool_lookup", return_value=""):
            w.save_its_settings_to_store()
        self.assertTrue(w.settings["its_password_saved"])

    def test_default_groups_are_not_local_examples(self):
        self.assertEqual(gtk.known_groups_from_bases([]), [])
