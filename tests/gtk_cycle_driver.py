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
GLib.idle_add(w.close)
Gtk.main()
