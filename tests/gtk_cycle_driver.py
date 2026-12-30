"""Helper for test_gtk_cycles. Use a disposable HOME exclusively."""
from updater1c_gtk import MainWindow, BaseDialog, Gtk, GLib
import u1c_ibases_bidirectional as sync
import os, json, sys, copy
from pathlib import Path
from unittest.mock import patch
home = Path.home()
if len(sys.argv) != 3 or home != Path(sys.argv[1]) or os.environ.get('DBUS_SESSION_BUS_ADDRESS') != 'disabled:':
    raise SystemExit('Use test_gtk_cycles.py')
i = int(sys.argv[2])
masks = ['', '8.*', '8.3.*', '8.5.*', '8.3', '8.5.1.1529', '', '8.5', '8.3.27.2214', '8.*']
config = home / '.config/updater1c-linux/config.json'
path = home / '.1C/1cestart/ibases.v8i'
if i == 0:
    assert not config.exists()
    config.parent.mkdir(parents=True, exist_ok=True)
    bases = []
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = ''
    for tag in 'abc':
        base = home / tag
        base.mkdir()
        group = 'Main/Sub' if tag != 'c' else 'Second'
        bases.append(dict(name='Example' + tag, kind='file', connect=str(base), group=group, marker=tag, comment='orig', config_name='БухгалтерияПредприятия', config_version='3.0.213.17', launch_parameters='/Lru'))
        raw += f'[Example{tag}]\r\nConnect=File="{base}";\r\nFolder=/{group}\r\nID=00000000-0000-4000-8000-00000000000{tag}\r\nVersion=8.*\r\nApp=Auto\r\nExtra=keep\r\n'
    path.write_bytes(b'\xef\xbb\xbf' + raw.encode())
    config.write_text(json.dumps({'bases': bases, 'settings': {'one_c_ibases_path': str(path)}}))
w = MainWindow()

def flush():
    while Gtk.events_pending():
        Gtk.main_iteration_do(False)
flush()

if i == 0:
    # Проверяем в том числе скрытую вкладку отчёта. Её минимальная
    # высота влияла и на доступность управления базами в Astra Linux.
    w.notebook.set_current_page(3)
    flush()
    minimum, _ = w.get_preferred_size()
    assert minimum.width <= 1248 and minimum.height <= 680, (minimum.width, minimum.height)
    w.notebook.set_current_page(0)
    flush()
    assert all(b.get_mapped() for b in w._base_action_buttons.values())

def marks():
    return ''.join((b.get('marker', 'z') for b in w.bases))

def select(row):
    w.base_tree.expand_all()
    w.base_tree.get_selection().select_path(row)
    assert w.selected_base_index() >= 0

def edit(cancel=False):

    def dialog(dlg):
        dlg.platform.set_text('8.3.1.1' if cancel else masks[i])
        dlg.name.set_text('Cancel' if cancel else 'Edited' + str(i))
        dlg.client_mode.set_active(0)
        return Gtk.ResponseType.CANCEL if cancel else Gtk.ResponseType.OK
    with patch.object(BaseDialog, 'run', dialog), patch.object(w, 'show_add_base_error', side_effect=AssertionError):
        w.on_edit_base()
    flush()
if i == 0:
    assert marks() == 'abc'
    select('0:0:1')
    w.on_move_selected_base_up()
    assert marks() == 'bac'
else:
    assert marks() == ('bac' if i <= 3 else 'bacz'), marks()
    assert w.bases[0]['platform_version'] == masks[i - 1]
    assert w.bases[0]['name'] == 'Edited' + str(i - 1)
assert w.bases[0]['group'] == 'Main/Sub'
if i < 10:
    select('0:0:0')
    saved = (config.read_bytes(), path.read_bytes(), copy.deepcopy(w.bases))
    edit(cancel=True)
    assert saved == (config.read_bytes(), path.read_bytes(), w.bases)
    select('0:0:0')
    edit()
    assert w.bases[0]['platform_version'] == masks[i], w.bases[0]['platform_version']
    assert w.bases[0]['name'] == 'Edited' + str(i)
    assert w.bases[0]['launch_parameters'] == '/Lru'
    assert w.bases[0]['comment'] == 'orig'
    if i == 3:
        with path.open('ab') as out:
            out.write(f'[Extra]\r\nConnect=File="{home}/z";\r\nID=00000000-0000-4000-8000-000000000005\r\nFolder=/Other\r\n'.encode())
    sync._reconcile_from_v8i(w, False)
    assert marks() == ('bac' if i < 3 else 'bacz')
raw = path.read_bytes()
sync._reconcile_from_v8i(w, False)
assert path.read_bytes() == raw and raw.count(b'Extra=keep') == 3
assert len(sync._pairs(sync._read_document(path), path)) == len(w.bases)
assert w.bases == json.loads(config.read_bytes())['bases']
print('CYCLE_OK', i, marks(), repr(w.bases[0]['platform_version']), w.bases[0]['group'], flush=True)
if i == 10:
    from updater1c_gtk import APP_VERSION, LaunchParamsDialog
    assert APP_VERSION == (Path(__file__).resolve().parents[1] / "VERSION").read_text().strip()
    params = LaunchParamsDialog(w)
    params.show_all()
    flush()
    display = w.get_display()
    area = (display.get_primary_monitor() or display.get_monitor(0)).get_workarea()
    assert params.get_size()[0] <= area.width and params.get_size()[1] <= area.height
    params.destroy()
    # После перемещения, редактирования и перезапуска проверяем обработчики
    # вплоть до создания процесса. Платформа в этом тесте не нужна.
    select('0:0:0')
    def check_launch(action, expected):
        w._last_launch_guard = {}
        args = ['1cv8', expected]
        with patch.object(w, 'build_1c_launch_args', return_value=args) as build, \
                patch('subprocess.Popen') as launch:
            action()
            # Подбор компонентов перенесён в поток, создание процесса осталось в GTK.
            import time
            limit = time.monotonic() + 4
            while w._pending_launches and time.monotonic() < limit:
                flush()
                time.sleep(0.01)
            build.assert_called_once()
            assert build.call_args.args == (expected,)
            assert build.call_args.kwargs['record']['connect']
            launch.assert_called_once()
            assert launch.call_args.args[0] == args
    for label, mode in [('Запустить', 'ENTERPRISE'), ('Конфигуратор', 'DESIGNER')]:
        check_launch(lambda: w._base_action_buttons[label].emit('clicked'), mode)
        menus = []
        with patch.object(Gtk.Menu, 'popup_at_pointer', lambda menu, *_: menus.append(menu)):
            w.show_base_context_menu(None)
        item = next(item for item in menus[0].get_children() if item.get_label() == label)
        check_launch(item.activate, mode)
        menus[0].destroy()
    check_launch(lambda: w.base_tree.row_activated(
        Gtk.TreePath.new_from_string('0:0:0'), w.base_tree.get_column(1)), 'ENTERPRISE')
    # Закрытие диалога не должно разрывать связь кнопки отчёта с очередью.
    from unittest.mock import Mock
    import threading
    import time
    import secrets
    import updater1c_gtk as app

    def until(condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            flush()
            time.sleep(0.01)
        assert condition()

    def choose(dialog):
        dialog.download_dir.set_text(str(home))
        return Gtk.ResponseType.OK

    from core.onec_download_client import save_verified

    def cancel_button(widget):
        if isinstance(widget, Gtk.Button) and widget.get_mapped() and widget.get_sensitive():
            if 'отменить' in (widget.get_label() or '').casefold():
                return widget
        if isinstance(widget, Gtk.Container):
            for child in widget.get_children():
                button = cancel_button(child)
                if button is not None:
                    return button

    archive = home / 'probe.zip'
    existing = home / 'previous.zip'
    existing.write_bytes(b'preserved')

    class Response:
        status_code = 200
        headers = {'Content-Type': 'application/zip'}

        def iter_content(self, chunk_size):
            yield b'X' * chunk_size
            started.set()
            assert resume.wait(4)
            yield b'Y'

        def close(self):
            closed.set()

    def transfer(*args, cancel_checker, **kwargs):
        assert threading.current_thread() is not threading.main_thread()
        try:
            return save_verified(Response, archive, cancelled=cancel_checker)
        finally:
            observed.append(cancel_checker())

    for attempt in range(2):
        closed = threading.Event()
        started = threading.Event()
        resume = threading.Event()
        observed, states = [], []
        other_process = Mock()
        other_process.poll.return_value = 0
        with patch.dict(w.settings, its_login="synthetic"), \
                patch.object(w, '_active_process', other_process), \
                patch.object(app.PlatformDownloadDialog, "run", choose), \
                patch.object(app.PlatformDownloadDialog, "get_queue_items", return_value=[{}]), \
                patch.object(app, "_password_reader", lambda _: lambda: secrets.token_hex(12)), \
                patch.object(app, "download_by_releases_version_file", transfer), \
                patch.object(w, "set_current_operation", lambda **kw: states.append(kw.get("status"))):
            w.on_download_platform()
            until(started.is_set)
            try:
                assert not w._download_cancel.is_set()
                until(lambda: cancel_button(w) is not None)
                parts = list(home.glob('*.part'))
                assert len(parts) == 1 and parts[0].stat().st_size > 0
                cancel_button(w).emit('clicked')
            finally:
                resume.set()
            until(lambda: w._download_cancel is None)
            assert observed == [True] and closed.is_set()
            assert existing.read_bytes() == b'preserved'
            assert not archive.exists() and not list(home.glob('*.part'))
            assert states[-1] == 'отменено' and 'ошибка' not in states
            other_process.poll.assert_not_called()

GLib.idle_add(w.close)
Gtk.main()
