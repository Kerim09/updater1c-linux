"""Оболочка сборки. Код исполнителя и ожидаемый хеш фиксируются при сборке."""


def execute(data, graphical):
    import shlex
    program = "/usr/bin/pkexec" if graphical else "/usr/bin/sudo"
    if not Path(program).is_file():
        raise RuntimeError("Запустите в терминале sudo bash " + shlex.quote(sys.argv[0]))
    # В системный процесс поступает уже прочитанный архив. Повторного открытия
    # файла из каталога загрузок после авторизации нет.
    cmd = [program, PYTHON, "-IBc", WORKER, *sys.argv[1:]]
    result = subprocess.run(cmd, input=data, capture_output=True)
    if result.returncode in (126, 127):
        raise RuntimeError("Авторизация отменена или недоступна. Повторите попытку либо выполните sudo bash "
                           + shlex.quote(sys.argv[0]))
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-900:] or "Установка прервана")
    return result.stdout.decode(errors="replace").strip()


def gui(data, files, args):
    import threading
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk, GdkPixbuf, GLib
    except (ImportError, ValueError):
        raise RuntimeError("Для окна установите python3-gi и gir1.2-gtk-3.0 или используйте sudo bash с файлом .run")
    version = files[APP+"VERSION"][0].decode().strip()
    old = current_version()
    action = ("Удалить" if args.remove else "Восстановить" if args.rollback else
              "Переустановить" if old == version else "Обновить" if old else "Установить")
    window = Gtk.Window(title="Установка Обновлятор 1С Linux")
    window.set_default_size(520, -1)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin=22)
    window.add(box)
    row = Gtk.Box(spacing=16)
    box.add(row)
    loader = GdkPixbuf.PixbufLoader.new_with_type("png")
    loader.set_size(76, 76)
    loader.write(files[APP+"updater1c.png"][0])
    loader.close()
    image = loader.get_pixbuf()
    window.set_icon(image)
    row.add(Gtk.Image.new_from_pixbuf(image))
    title = Gtk.Label(xalign=0)
    title.set_markup("<span size='x-large' weight='bold'>Обновлятор 1С Linux</span>\nВерсия " + version)
    row.add(title)
    box.add(Gtk.Separator())
    box.add(Gtk.Label(label="Текущая версия     " + (old or "не установлена") +
                      "\nДействие                  " + action + "\nКаталог                     /opt/updater1c-linux",
                      xalign=0))
    box.add(Gtk.Label(label="Настройки, список баз и пароли будут сохранены.", xalign=0))
    status = Gtk.Label(label="Проверка зависимостей…", xalign=0, wrap=True, max_width_chars=53)
    box.add(status)
    bar = Gtk.ProgressBar()
    box.add(bar)
    details = Gtk.Expander(label="Показать подробности")
    log = Gtk.Label(xalign=0, selectable=True, wrap=True, max_width_chars=54)
    log.set_text("Архив проверен. Файлов " + str(len(files)))
    details.add(log)
    box.add(details)
    buttons = Gtk.Box(spacing=10)
    box.pack_end(buttons, False, False, 0)
    close = Gtk.Button(label="Отмена")
    start = Gtk.Button(label=action)
    start.set_sensitive(False)
    start.get_style_context().add_class("suggested-action")
    for b in (start, close):
        buttons.pack_end(b, False, False, 0)
    busy = done = False
    window.connect("delete-event", lambda *_: busy)
    window.connect("destroy", Gtk.main_quit)
    close.connect("clicked", lambda *_: window.destroy())

    def ready(ok):
        status.set_text("Зависимости проверены" if ok else "Недостающие пакеты будут установлены через APT")
        start.set_sensitive(True)

    def finish(ok, message):
        nonlocal busy, done
        busy, done = False, ok
        log.set_text(message)
        start.set_sensitive(True)
        close.set_sensitive(True)
        bar.set_fraction(float(ok))
        if ok:
            result = {"Обновить": "обновлён", "Удалить": "удалён", "Восстановить": "восстановлен"}
            status.set_text("Обновлятор 1С Linux успешно " + result.get(action, "установлен"))
            start.set_label("Запустить приложение")
            start.set_visible(not args.remove)
            close.set_label("Закрыть")
        else:
            status.set_text(message)
            details.set_expanded(True)

    def work():
        try:
            message = execute(data, True)
        except Exception as exc:
            GLib.idle_add(finish, False, str(exc))
        else:
            GLib.idle_add(finish, True, message)

    def pulse():
        if busy:
            bar.pulse()
        return busy

    def click(*_):
        nonlocal busy
        if done:
            subprocess.Popen(["/usr/local/bin/updater1c-linux"], start_new_session=True)
            window.destroy()
            return
        busy = True
        status.set_text("Авторизация и выполнение операции…")
        close.set_sensitive(False)
        start.set_sensitive(False)
        GLib.timeout_add(90, pulse)
        threading.Thread(target=work, daemon=True).start()

    start.connect("clicked", click)
    window.show_all()
    threading.Thread(target=lambda: GLib.idle_add(ready, dependencies()), daemon=True).start()
    Gtk.main()


def main():
    try:
        args = options()
        data = Path(sys.argv[0]).read_bytes().split(b"\n__PAYLOAD_BELOW__\n", 1)[-1]
        files = load_payload(data, DIGEST)
        if not os.geteuid() or args.verify:
            install(data, DIGEST, sys.argv[0] == "/usr/lib/updater1c-linux/setup.run")
        elif os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"):
            gui(data, files, args)
        else:
            print(execute(data, False))
    except Exception as exc:
        sys.exit("Установка не выполнена. " + str(exc))
