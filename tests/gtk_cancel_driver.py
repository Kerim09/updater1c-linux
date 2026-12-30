"""Управляемая передача ZIP в изолированном процессе GTK."""
import hashlib
import io
import os
from pathlib import Path
import secrets
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

home = Path.home()
if sys.argv[1:] != [str(home)] or os.environ.get("DBUS_SESSION_BUS_ADDRESS") != "disabled:":
    raise SystemExit("Используйте test_cancel_transfer.py")

import updater1c_gtk as app
from gi.repository import GLib, Gtk
from core.onec_download_client import OneCDownloadSession
from core.onec_releases_client import OneCReleasesClient


def wait(condition):
    end = time.monotonic() + 5
    while not condition() and time.monotonic() < end:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        time.sleep(0.005)
    assert condition(), (states, calls)


def button(widget):
    if isinstance(widget, Gtk.Button) and widget.get_mapped() and widget.get_sensitive():
        if "отменить" in (widget.get_label() or "").casefold():
            return widget
    if isinstance(widget, Gtk.Container):
        for child in widget.get_children():
            found = button(child)
            if found is not None:
                return found


def choose(dialog):
    dialog.download_dir.set_text(str(home))
    dialog.unpack.set_active(False)
    return Gtk.ResponseType.OK


def platform(branch, name):
    version = branch + ".1.1"
    return dict(fileName=name, title=name, version=version,
                url="https://releases.1c.ru/version_file?nick=" + app.releases_platform_nick(version) + "&ver=" + version)


def reply(client, page):
    assert threading.current_thread() is not threading.main_thread()
    return SimpleNamespace(url=page, text='<a href="https://dl01.1c.ru/file">Скачать</a>Контрольная сумма SHA-256: ' + sha)


def status(**kw):
    assert threading.current_thread() is threading.main_thread()
    states.append(kw.get("status"))
    original(**kw)


class Stream:
    status_code = 200

    def __init__(self, *_args, **_kwargs):
        self.headers = {"Content-Type": "application/zip", "Content-Length": str(len(body))}
        calls.append(self)
        self.closed = False

    def iter_content(self, chunk_size):
        yield body[:chunk_size]
        if pause:
            waiting.set()
            assert resume.wait(4)
        yield body[chunk_size:]

    def close(self):
        self.closed = True


cfu = b"\x3c\xdd" + b"x" * 510000
data = io.BytesIO()
with zipfile.ZipFile(data, "w") as archive:
    archive.writestr("1cv8.cfu", cfu)
body = data.getvalue()
sha = hashlib.sha256(body).hexdigest()
prior = home / "prior.zip"
prior.write_bytes(body)
identity = prior.stat()
items = [dict(updateFileName="1cv8.cfu", versionNumber="3.0.2." + v,
              updateFileUrl="https://dl01.1c.ru/file", updateFileFormat="ZIP", size=len(body)) for v in ("1", "2")]
info = dict(upgradeSequence=["1", "2"], programVersionUin="example", configurationVersion="3.0.2.2")
bases = [dict(name=name, kind="file", config_version="3.0.1.1") for name in ("A", "B")]
w = app.MainWindow()
original = w.set_current_operation
w.switch_to_report_tab()
states, calls, queue = [], [], []
wait(lambda: button(w))
waiting, resume = threading.Event(), threading.Event()

with patch.dict(w.settings, its_login="fixture", updates_dir=str(home)), \
        patch.object(w, "bases", bases), patch.object(w, "gtk_operation_target_indices", return_value=[0, 1]), \
        patch.object(w, "guess_update_program_for_base", return_value="Accounting"), \
        patch.object(app, "select_platform_exe_for_base", return_value="/fixture/8.3.1.1/1cv8"), \
        patch.object(app, "_password_reader", lambda _: lambda: secrets.token_hex(18)), \
        patch.object(app.GtkOneCUpdateApi, "check_conf_update", return_value=info) as check, \
        patch.object(app.GtkOneCUpdateApi, "get_conf_download_data", return_value=items), \
        patch.object(app.PlatformDownloadDialog, "run", choose), \
        patch.object(app.PlatformDownloadDialog, "get_queue_items", return_value=queue), \
        patch.object(OneCReleasesClient, "get", reply), patch.object(OneCDownloadSession, "get", Stream), \
        patch.object(w, "set_current_operation", status):
    with patch.object(app.PlatformDownloadDialog, "run", return_value=Gtk.ResponseType.DELETE_EVENT):
        w.on_download_platform()
        assert w._download_cancel is None and not calls

    def unpack(archive, target, log, *, cancel):
        target.mkdir()
        (target / "part").touch()
        waiting.set()
        assert resume.wait(4)
        assert cancel.is_set()
        return target

    def extract(dialog):
        dialog.download_dir.set_text(str(home))
        dialog.unpack.set_active(True)
        dialog.delete_after.set_active(True)
        return Gtk.ResponseType.OK

    queue[:] = [platform("8.3", "prior.zip")]
    with patch.object(app.PlatformDownloadDialog, "run", extract), patch.object(app, "unpack_platform_archive", unpack):
        w.on_download_platform()
        wait(waiting.is_set)
        button(w).emit("clicked")
        resume.set()
        wait(lambda: w._download_cancel is None)
        assert states[-1] == "отменено" and not calls and prior.read_bytes() == body
        assert not list(home.glob(".unpack-*")) and not (home / "prior").exists()

    for branch, pause in [("8.3", True), ("8.3", False), ("CFU", True), ("CFU", False),
                          ("CF", True), ("8.5", True)]:
        states.clear()
        calls.clear()
        check.reset_mock()
        waiting.clear()
        resume.clear()
        name = branch + ".zip"
        queue[:] = [platform(branch, x) for x in ("prior.zip", name, "later.zip")]
        if branch == "CFU":
            w.on_download_updates_real()
        elif branch == "CF":
            url = "https://releases.1c.ru/version_file?nick=Accounting30&ver=3.0.1.1"
            with patch.object(w, "require_current_base_dict", return_value=bases[0]), \
                    patch.object(OneCReleasesClient, "version_files", return_value=[dict(fileName="1cv8.cf", url=url)]):
                w.on_download_full_configuration_distribution()
                wait(waiting.is_set)
        else:
            w.on_download_platform()
        if pause:
            wait(lambda: waiting.is_set() or w._download_cancel is None)
            assert waiting.is_set(), (states, calls)
            assert len(list(home.rglob("*.part"))) == 1
            w.on_download_updates_real()
            w.on_download_platform()
            assert len(calls) == 1
            if branch == "8.5":
                # Закрывается рабочее окно с отчётом, а не уже уничтоженный диалог выбора.
                GLib.idle_add(w.close)
                GLib.timeout_add(100, resume.set)
                GLib.timeout_add_seconds(5, Gtk.main_quit)
                Gtk.main()
                assert not w.get_visible()
            else:
                button(w).emit("clicked")
                button(w).emit("clicked")
                resume.set()
        wait(lambda: w._download_cancel is None)
        assert not list(home.rglob("*.part")) and not list(home.rglob(".verified-*"))
        assert prior.stat().st_ino == identity.st_ino and prior.stat().st_mtime_ns == identity.st_mtime_ns
        assert prior.read_bytes() == body and all(s.closed for s in calls)
        assert not getattr(w, "_download_updates_running", False)
        wait(lambda: not any(t.name.startswith("updater1c-") and t.name.endswith("-download")
                             for t in threading.enumerate()))
        if pause:
            assert len(calls) == 1 and states[-1] == "отменено", states
            assert not (home / name).exists()
            if branch == "CFU":
                assert check.call_count == 1 and not list(home.rglob("*.cfu"))
            if branch == "CF":
                assert not list(home.rglob("*.cf"))
            if branch == "8.3":
                assert not (home / "later.zip").exists()
        else:
            assert len(calls) == 2 and states[-1] in ("готово", "Скачивание завершено"), states
            if branch == "CFU":
                assert check.call_count == 2
                assert [p.read_bytes() for p in home.rglob("*.cfu")] == [cfu, cfu]
            else:
                assert (home/name).read_bytes() == (home/"later.zip").read_bytes() == body
        if branch != "8.5":
            assert button(w) and button(w).get_sensitive()
        print(branch, states[-1], len(calls))
print("CANCEL_OK")
