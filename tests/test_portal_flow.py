"""Проверки цепочки входа, загрузки и сверки с метаданными. Сеть отключена."""

import base64
import hashlib
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import traceback
import unittest
from unittest.mock import patch
import zipfile

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "gtk_port")]

from core import onec_download_client as files
from core.onec_releases_client import OneCReleasesClient
from core.onec_products import identify, storage_folder
import u1c_credentials_session as credentials
import u1c_secret_service as vault
import updater1c_gtk as gtk


PORTAL = "https://login.1c.ru/login"
HOST = "https://dl05.1c.ru"
FILE = HOST + "/public/file/get/URL_MARKER"
FORM = """<form method="post" action="/login">
<input type="text" name="username"><input type="password" name="password">
<input type="hidden" name="execution" value="STATE_MARKER">
<input type="hidden" name="_eventId" value="submit"></form>"""


def response(url, body=b"", status=200, location=None):
    r = requests.Response()
    r.status_code, r.url = status, url
    r._content = body.encode() if isinstance(body, str) else body
    r.encoding, r._content_consumed = "utf-8", True
    r.headers["Content-Type"] = "text/html" if isinstance(body, str) else "application/octet-stream"
    if location:
        r.headers["Location"] = location
    return r


class Portal(unittest.TestCase):
    def setUp(self):
        self.c = OneCReleasesClient("fixture", "PASSWORD_MARKER")
        self.addCleanup(self.c.session.close)

    def check_private(self, call):
        try:
            call()
        except (RuntimeError, ValueError):
            self.assertNotIn("MARKER", traceback.format_exc())
        else:
            self.fail("Ожидалась контролируемая ошибка")

    def test_corrupt_value_not_migrated(self):
        with patch.object(vault, "_secretstorage_lookup", return_value="bad\ufffd"), \
                patch.object(vault, "store") as store:
            vault.lookup("fixture")
            store.assert_not_called()
        with patch.object(credentials, "_secret_tool_lookup", side_effect=["bad\ufffd", "ok"]) as get:
            self.assertEqual("ok", credentials.read_its_secret())
            self.assertEqual(2, get.call_count)

    def test_no_secret_if_all_slots_unusable(self):
        with patch.object(credentials, "_secret_tool_lookup", return_value="\ufffd"):
            self.assertEqual("", credentials.read_its_secret())

    def test_existing_provider_does_not_open_second_wallet(self):
        collection = SimpleNamespace(is_locked=lambda: False, search_items=lambda attrs: [])
        with patch.object(vault, "_collections", return_value=[collection]), \
                patch.object(vault, "_keyring_lookup") as fallback, patch.object(vault, "_cli") as cli, \
                patch.dict(sys.modules, {"keyring": SimpleNamespace(delete_password=fallback)}):
            self.assertEqual("", vault.lookup("fixture"))
            self.assertFalse(vault.clear("fixture"))
            fallback.assert_not_called()
            cli.assert_not_called()

    def test_delete_both_storage_formats_without_new_wallet(self):
        entries = [{"service": vault.SERVICE, key: "fixture"} for key in ("account", "username")]
        def search(attrs):
            if attrs not in entries:
                return []
            return [SimpleNamespace(is_locked=lambda: False, delete=lambda: entries.remove(attrs))]
        collection = SimpleNamespace(search_items=search)
        with patch.object(vault, "_collections", return_value=[collection]):
            self.assertTrue(vault.clear("fixture"))
            self.assertEqual([], entries)

    def test_changed_login_cannot_reuse_cached_store(self):
        w = SimpleNamespace(settings={"its_login": "new", "its_secret_login": "old"})
        with patch.object(credentials, "read_its_secret") as get:
            self.assertEqual("", credentials._lookup_its(w))
            get.assert_not_called()

    def test_locked_store_never_writes_elsewhere(self):
        locked = SimpleNamespace(is_locked=lambda: True, unlock=lambda: None)
        with patch.object(vault, "_collections", return_value=[locked]), \
                patch.object(vault, "_cli") as cli:
            self.assertFalse(vault.store("fixture", "MARKER", "тест"))
            cli.assert_not_called()

    def test_sso_and_file_service(self):
        base = self.c.BASE_URL
        def form(host):
            return response(PORTAL + "?service=" + host + "/public/security_check", FORM)
        def redirect(host):
            return response(PORTAL, status=302, location=host+"/public/security_check?ticket=MARKER")
        with patch.object(self.c.session, "get", side_effect=[
            form(base), response(base), response(base + "/project/Platform83"),
            response(FILE, status=302, location=form(HOST).url), form(HOST),
            response(HOST, status=302, location=FILE), response(FILE, b"bytes"),
        ]) as get, patch.object(self.c.session, "post", side_effect=[redirect(base), redirect(HOST)]) as post:
            self.c.get("/project/Platform83")
            got = files.OneCDownloadSession("fixture", "fixture", catalog=self.c).get(FILE)
            self.assertEqual(b"bytes", got.content)
            self.assertEqual(2, post.call_count)
            for call in post.call_args_list:
                self.assertEqual((PORTAL,), call.args)
                self.assertFalse(call.kwargs["allow_redirects"])
                self.assertEqual("STATE_MARKER", call.kwargs["data"]["execution"])
            for call in get.call_args_list:
                self.assertNotIn("Authorization", call.kwargs.get("headers", {}))
                self.assertFalse(call.kwargs["allow_redirects"])

    def test_no_replay_or_foreign_service(self):
        service = "?service=https://releases.1c.ru/public/security_check"
        for url, body in [(PORTAL + service, FORM.replace("/login", "//external.invalid/")),
                          (PORTAL + service, FORM + "captcha"),
                          (PORTAL + service, FORM.replace("execution", "otp")),
                          (PORTAL + service + "&service=x", FORM),
                          (PORTAL + "?service=https://other.invalid/", FORM)]:
            with patch.object(self.c.session, "post") as post:
                self.check_private(lambda: self.c._sign_in(response(url, body)))
                post.assert_not_called()
        with patch.object(self.c.session, "post", return_value=response(
                PORTAL, "BODY_MARKER", 307, "https://other.invalid/")) as post:
            self.check_private(lambda: self.c._sign_in(response(PORTAL + service, FORM)))
            self.assertEqual(1, post.call_count)

    def test_expired_session_reauth_once(self):
        self.c._authenticated = True
        with patch.object(self.c, "_request", side_effect=[
                response(PORTAL, "MARKER"), response(self.c.BASE_URL),
                response(PORTAL, "MARKER")]) as get:
            self.check_private(lambda: self.c.get("/project/Platform83"))
            self.assertEqual(3, get.call_count)
            self.assertFalse(self.c._authenticated)

    def test_errors_safe_for_traceback(self):
        api = gtk.GtkOneCUpdateApi("fixture", "PASSWORD_MARKER")
        for text in ('{"errorName":"authorization","errorMessage":"BODY_MARKER"}',
                     '{"errorName":"subscription","info":"BODY_MARKER"}', "BODY_MARKER"):
            with patch.object(requests.Session, "post", return_value=response(PORTAL, text)):
                self.check_private(lambda: api.get_conf_download_data(["a"], "b"))
                self.check_private(lambda: self.c._get_ticket("releases.1c.ru"))
        with patch.object(requests.Session, "post", side_effect=requests.Timeout("URL_MARKER")):
            self.check_private(lambda: api.get_conf_download_data(["a"], "b"))

    def test_foreign_file_redirect(self):
        with patch.object(self.c.session, "get", return_value=response(
                FILE, status=302, location="https://dl05.1c.ru.other.invalid/MARKER")) as get:
            self.check_private(lambda: files.OneCDownloadSession("fixture", "p", catalog=self.c).get(FILE))
            self.assertEqual(1, get.call_count)


class Integrity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name) / "1cv8.cfu"
        data = b"\x3c\xdd" + b"x" * 2300
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(self.dest.name, data)
        self.body = buf.getvalue()
        self.item = dict(updateFileFormat="ZIP", size=len(self.body), updateFileName=self.dest.name,
                         hashSum=base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode())

    def test_size_and_hash_are_for_different_objects(self):
        for overrides in ({"size": 100}, {"hashSum": "invalid!"}, {"hashSum": "a"*24},
                          {"updateFileName": "another.cfu"}):
            with self.assertRaises(RuntimeError):
                files.save_verified(lambda: response(FILE, self.body), self.dest,
                                    update=dict(self.item, **overrides))
            self.assertEqual([], list(self.dest.parent.iterdir()))
        files.save_verified(lambda: response(FILE, self.body), self.dest, update=self.item)
        self.assertEqual(self.body, self.dest.read_bytes())

    def test_sha512_and_cached_file(self):
        sha = hashlib.sha512(self.body).hexdigest()
        text = "<b>Контрольная сумма SHA-512:</b> <span>" + sha + "</span>"
        self.assertEqual(sha, OneCReleasesClient.file_checksum(text))
        self.dest.write_bytes(self.body)
        self.assertEqual(self.dest, files.save_verified(None, self.dest, expected=sha))
        with self.assertRaises(FileExistsError):
            files.save_verified(None, self.dest, expected="0"*128)
        self.assertEqual(self.body, self.dest.read_bytes())

    def test_space_checked_before_read(self):
        r = response(FILE, self.body)
        r.headers["Content-Length"] = "7000"
        with patch("shutil.disk_usage", return_value=SimpleNamespace(free=1)), \
                patch.object(r, "iter_content") as chunks, self.assertRaisesRegex(RuntimeError, "места"):
            files.save_verified(lambda: r, self.dest)
        chunks.assert_not_called()

    def test_concurrent_writer(self):
        def fetch():
            self.dest.write_bytes(b"local")
            return response(FILE, self.body)
        with self.assertRaises(FileExistsError):
            files.save_verified(fetch, self.dest)
        self.assertEqual(b"local", self.dest.read_bytes())

    def test_editions_and_case_sensitive_paths(self):
        self.assertEqual("Enterprise20", identify("УправлениеПредприятием", "2.5.27.52").api)
        self.assertEqual("DocMngCorp", identify("ДокументооборотКорп", "2.1.37.5").api)
        # Подтверждено разными templatePath одного API в настоящих цепочках.
        self.assertEqual("DocMngCorp", identify("ДокументооборотКОРП", "3.0.21.3").api)
        self.assertFalse(identify("ДокументооборотКОРП", "3.1.1.15"))
        self.assertEqual("DocMngCorp3", storage_folder("DocMngCorp", "3.0.21.3"))
        self.assertEqual("DocMngCorp", storage_folder("DocMngCorp", "2.1.38.11"))
        with self.assertRaises(ValueError):
            storage_folder("DocMngCorp", "")
        self.assertEqual("ContractsProf", storage_folder("Contracts"))
        self.assertEqual("Contracts", identify("Договоры", "1.0.7.1").api)
        self.assertEqual("SmallBusiness", identify("УправлениеНебольшойФирмой", "3.0.15.111").api)
        self.assertEqual("smallbusiness", storage_folder("SmallBusiness"))
        for folder in ("HRM", "hrm", "AccountingCorp", "AccountingCORP"):
            self.assertEqual(folder, storage_folder(folder))
        self.assertEqual("3.1.40.24", gtk.update_item_release_version(
            {"templatePath": r"1c\hrm\3_1_40_24"}, "3.1.40.31"))

    def test_target_os_is_not_bundled_client(self):
        for title, wanted in [("Сервер (64-bit) для Windows + Тонкий клиент для Linux", False),
                              ("Сервер (64-bit) для Linux + Тонкий клиент для Windows", True)]:
            self.assertEqual(wanted, gtk.platform_link_matches_filters(
                title, "Сервер", "Linux", True, False, False, False))
