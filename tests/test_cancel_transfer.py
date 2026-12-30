"""Проверки отмены без доступа к ИТС и пользовательским настройкам."""
import io
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from core import onec_download_client as files


class CancelTransfer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name) / "client.zip"
        self.stop = files.DownloadCancel()

    def test_waiting_for_first_byte_and_slow_read(self):
        import requests
        # Файловый сервис представлен парой локальных сокетов. Проверяем
        # пробуждение recv, включая случай без единого байта ответа.
        for first in (b"", b"x"):
            with requests.Session() as session:
                left, right = socket.socketpair()
                with left, right:
                    left.settimeout(4)
                    right.settimeout(2)
                    stop = files.DownloadCancel()
                    pool = session.get_adapter("https://").poolmanager
                    original = pool.pool_classes_by_scheme["https"]
                    stop.bind(session)
                    with requests.Session() as other:
                        self.assertIs(other.get_adapter("https://").poolmanager.pool_classes_by_scheme["https"], original)
                    conn = pool.pool_classes_by_scheme["https"].ConnectionCls("fixture.invalid")
                    with patch.object(original.ConnectionCls, "connect", lambda c: setattr(c, "sock", left)):
                        conn.connect()
                    if first:
                        right.sendall(first)
                    waiting = threading.Event()
                    result = []

                    def read():
                        if first:
                            result.append(left.recv(1))
                        waiting.set()
                        result.append(left.recv(1))

                    reader = threading.Thread(target=read)
                    reader.start()
                    self.assertTrue(waiting.wait(2))
                    stop.set()
                    stop.set()
                    reader.join(2)
                    self.assertFalse(reader.is_alive())
                    self.assertEqual(result, ([first] if first else []) + [b""])
                    self.assertEqual(right.recv(1), b"")
                    conn.close()

    def test_cancel_before_request_or_on_last_block(self):
        import requests
        body = io.BytesIO()
        with zipfile.ZipFile(body, "w") as archive:
            archive.writestr("a", b"fixture")
        response = requests.Response()
        response.status_code = 200
        response._content = body.getvalue()
        response._content_consumed = True
        calls = []

        def fetch():
            calls.append(True)
            return response

        def cancel(*_):
            self.stop.set()

        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "отменена"):
                files.save_verified(fetch, self.dest, cancelled=self.stop, progress=cancel)
            self.assertEqual(list(self.dest.parent.iterdir()), [])
        self.assertEqual(len(calls), 1)
        files.save_verified(fetch, self.dest, cancelled=files.DownloadCancel())
        self.assertEqual(self.dest.read_bytes(), body.getvalue())

    def test_cancel_after_validation_before_publish(self):
        import requests
        response = requests.Response()
        response.status_code = 200
        response._content = b"#!/bin/sh\n" + b" " * 2048
        response._content_consumed = True
        validate = files.validate_distribution

        def checked(*args, **kwargs):
            result = validate(*args, **kwargs)
            self.stop.set()
            return result

        with patch.object(files, "validate_distribution", checked), self.assertRaisesRegex(RuntimeError, "отменена"):
            files.save_verified(lambda: response, self.dest.with_suffix(".run"), cancelled=self.stop)
        self.assertEqual(list(self.dest.parent.iterdir()), [])

    @unittest.skipUnless(os.environ.get("DISPLAY"), "Для GTK нужен дисплей")
    def test_gtk_queue_retry_close(self):
        root = Path(__file__).resolve().parents[1]
        home = self.dest.parent
        (home / "run").mkdir(mode=0o700)
        env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home/".config"),
                   XDG_RUNTIME_DIR=str(home/"run"), XDG_CACHE_HOME=str(home/".cache"),
                   XDG_DATA_HOME=str(home/".local/share"), XDG_STATE_HOME=str(home/".local/state"),
                   DBUS_SESSION_BUS_ADDRESS="disabled:", GSETTINGS_BACKEND="memory",
                   PYTHONDONTWRITEBYTECODE="1", NO_AT_BRIDGE="1", GDK_BACKEND="x11",
                   PYTHONPATH=os.pathsep.join((str(root/"gtk_port"), str(root))))
        result = subprocess.run([sys.executable, str(root/"tests"/"gtk_cancel_driver.py"), str(home)],
                                cwd=home, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr[-1500:])
        self.assertIn("CANCEL_OK", result.stdout)
