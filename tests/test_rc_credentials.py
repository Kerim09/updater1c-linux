"""Проверки без сети и пользовательской службы секретов."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "gtk_port"), str(ROOT)]
import u1c_credentials_session as c
import updater1c_gtk as gtk
from core.onec_releases_client import _LoginForm


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = {}
        self.s = dict(its_login="alice", its_password_saved=True)
        self.legacy, self.compat, self.extra = c._legacy_slots()
        def store(key, value, label):
            self.db[key] = value
            return True
        def remove(accounts):
            for a in accounts:
                self.db.pop(a, None)
            return True
        for stub in (patch.dict(os.environ, HOME=self.tmp.name),
                     patch.object(c, "_secret_tool_lookup", side_effect=lambda k: self.db.get(k, "")),
                     patch.object(c, "_secret_tool_store", side_effect=store),
                     patch.object(c, "erase_accounts", side_effect=remove)):
            stub.start()
            self.addCleanup(stub.stop)

    def test_primary_and_legacy_precedence(self):
        self.db.update({self.legacy: "first", self.compat: "second", self.extra: "third"})
        self.assertEqual(c.read_its_secret(self.s), "first")
        self.db[self.legacy] = "bad\ufffd"
        self.assertEqual(c.read_its_secret(self.s), "second")
        del self.db[self.legacy]
        self.assertEqual(c.read_its_secret(self.s), "second")
        del self.db[self.compat]
        self.assertEqual(c.read_its_secret(self.s), "third")
        self.db.clear()
        self.assertFalse(c.read_its_secret(self.s))

    def test_switch_login_does_not_share_slots(self):
        self.db[self.compat] = "old"
        b = dict(self.s, its_login="bob", its_legacy_login="alice")
        self.assertFalse(c.read_its_secret(b))
        self.assertTrue(c._update_its(b, "changed"))
        self.assertEqual(c.read_its_secret(b), "changed")
        self.assertEqual(c.read_its_secret(self.s), "old")
        self.assertTrue(c._update_its(b, ""))
        self.assertEqual(c.read_its_secret(self.s), "old")

    def test_change_clear_and_stale_model(self):
        self.db[self.compat] = "original"
        self.assertTrue(c._update_its(self.s, "replacement"))
        stale = SimpleNamespace(settings=self.s.copy(), _its_password_runtime_cache="original",
                                get_its_password_for_update=lambda **kw: "original")
        read = gtk._password_reader(stale)
        self.assertTrue(c._update_its(self.s, "second"))
        self.assertFalse(read())
        self.assertEqual(c._lookup_its(stale), "second")
        self.assertTrue(c._update_its(self.s, ""))
        self.assertFalse(self.db)
        self.db[self.compat] = "returned-from-wallet"
        self.assertFalse(c._lookup_its(stale))
        self.assertFalse(c.read_its_secret(dict(self.s)))
        self.assertTrue(c._update_its(self.s, "third"))
        self.assertEqual(c.read_its_secret(self.s), "third")
        self.assertNotIn("third", c._index("alice").read_text())

    def test_pending_delete_survives_locked_provider(self):
        self.assertTrue(c._update_its(self.s, "private"))
        with patch.object(c, "erase_accounts", return_value=False):
            self.assertFalse(c._update_its(self.s, ""))
        self.assertTrue(self.db)
        self.assertFalse(c.read_its_secret(self.s))
        self.assertTrue(c._update_its(self.s, ""))
        self.assertFalse(self.db)

    def test_failed_change_does_not_replace_saved_secret(self):
        self.db[self.legacy] = "original"
        with patch.object(c, "_secret_tool_store", return_value=False):
            self.assertFalse(c._update_its(self.s, "replacement"))
        self.assertEqual(c.read_its_secret(self.s), "original")

    def test_unsaved_login_never_sends_typed_password(self):
        win = SimpleNamespace(settings=self.s, its_login_entry=SimpleNamespace(get_text=lambda: "bob"),
                              get_its_password_for_update=lambda **kw: "sensitive")
        self.assertFalse(gtk._password_reader(win)())

    def test_form_destination_and_html(self):
        form = ('<form method="post" action="/login"><input name="username">'
                '<input name="password" type="password"><input name="execution" type="hidden" value="state">'
                '<input type="hidden" name="_eventId" value="submit"></form>')
        url = "https://login.1c.ru/login?service=https://releases.1c.ru/public/security_check"
        parse = lambda u, text: _LoginForm.read(SimpleNamespace(url=u, text=text), "releases.1c.ru")
        self.assertTrue(parse(url, form))
        for u, html in ((url, form.replace("/login", "https://other.invalid/login")),
                        (url.replace("login.1c.ru", "login.1c.ru.invalid"), form),
                        (url.replace("releases.1c.ru", "other.invalid"), form),
                        (url, form + "captcha"), (url, form + form)):
            self.assertFalse(parse(u, html))
