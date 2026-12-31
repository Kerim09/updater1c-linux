"""Install a verified payload and reverse only the files changed by this transaction."""
import argparse
import contextlib
import datetime
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import tarfile


APP = "opt/updater1c-linux/"
SYSTEM = (
    "usr/local/bin/updater1c-linux",
    "usr/share/applications/io.github.kerim.updater1clinux.desktop",
    "usr/share/icons/hicolor/256x256/apps/updater1c-linux.png",
    "usr/local/bin/updater1c-gtk", "usr/local/bin/updater1c-linux-gtk",
    "usr/share/applications/updater1c-linux.desktop",
    "usr/share/applications/updater1c-linux-gtk.desktop",
    "usr/share/applications/io.github.kerim1c.updater1clinux.desktop",
    "usr/share/applications/io.github.kerim1c.updater1clinux.gtk.desktop",
    "usr/share/applications/updater1c-gtk.desktop",
    "usr/share/icons/hicolor/scalable/apps/updater1c-linux.svg",
    APP + "updater1c-linux.svg",

)
FLAGS = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY


@contextlib.contextmanager
def directory(root, relative="", create=False, mode=0o700, created=None):
    """Pin each component, including the project path, before using it."""
    fd = os.open("/", FLAGS)
    try:
        parts = Path(root).parts
        if not parts or parts[0] != "/" or ".." in parts:
            raise ValueError("Требуется абсолютный путь к проекту")
        for part in parts[1:]:
            child = os.open(part, FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        prefix = []
        for part in Path(relative).parts:
            if part in ("..", "/"):
                raise ValueError("Неверный путь")
            prefix.append(part)
            if create:
                try:
                    os.mkdir(part, mode, dir_fd=fd)
                    if mode == 0o755:
                        new = os.open(part, FLAGS, dir_fd=fd)
                        try:
                            os.fchmod(new, mode)
                        finally:
                            os.close(new)
                    if created is not None:
                        created.append("/".join(prefix))
                except FileExistsError:
                    pass
            child = os.open(part, FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_file(fd, name):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("Ожидался обычный файл")
        return f.read()


def snapshot(root, name):
    path = Path(name)
    try:
        with directory(root, path.parent) as fd:
            info = os.stat(path.name, follow_symlinks=False, dir_fd=fd)
            meta = dict(uid=info.st_uid, gid=info.st_gid, mode=stat.S_IMODE(info.st_mode),
                        mtime=info.st_mtime_ns)
            if stat.S_ISLNK(info.st_mode):
                return dict(meta, link=os.readlink(path.name, dir_fd=fd)), None
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Неверный тип или число ссылок файла")
            data = read_file(fd, path.name)
            return dict(meta, sha=sha(data)), data
    except FileNotFoundError:
        return None, None


def write_file(fd, name, data, meta):
    if meta is None:
        try:
            os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            pass
    else:
        temp = ".u1c-" + secrets.token_hex(12)
        try:
            if "link" in meta:
                os.symlink(meta["link"], temp, dir_fd=fd)
                os.chown(temp, meta["uid"], meta["gid"], dir_fd=fd, follow_symlinks=False)
            else:
                flags = os.O_EXCL | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW
                with os.fdopen(os.open(temp, flags, 0o600, dir_fd=fd), "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fchown(stream.fileno(), meta["uid"], meta["gid"])
                    os.fchmod(stream.fileno(), meta["mode"])
                    os.fsync(stream.fileno())
            if "mtime" in meta:
                os.utime(temp, ns=(meta["mtime"], meta["mtime"]), dir_fd=fd, follow_symlinks=False)
            os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
        finally:
            try:
                os.unlink(temp, dir_fd=fd)
            except FileNotFoundError:
                pass
    os.fsync(fd)


def save_blob(fd, name, blob):
    write_file(fd, name, blob, dict(mode=0o600, uid=os.geteuid(), gid=os.getegid()))
    if read_file(fd, name) != blob:
        raise OSError("Ошибка чтения резервной копии")


def apply(root, entries, created):
    for name, (meta, data) in entries.items():
        path = Path(name)
        if meta is None and snapshot(root, name)[0] is None:
            continue
        with directory(root, path.parent, create=meta is not None, mode=0o755, created=created) as fd:
            write_file(fd, path.name, data, meta)


def verify(root, desired):
    for name, (meta, _) in desired.items():
        actual, _ = snapshot(root, name)
        if meta is None:
            if actual is not None:
                raise OSError("Старый компонент не удалён")
        elif actual is None or any(actual.get(k) != v for k, v in meta.items()):
            raise OSError("Ошибка проверки установленного файла " + name)


def remove_empty(root, created):
    for name in reversed(created):
        path = Path(name)
        try:
            with directory(root, path.parent) as fd:
                os.rmdir(path.name, dir_fd=fd)
        except OSError:
            pass


def reverse_entries(fd, allowed):
    state = json.loads(read_file(fd, "state.json"))
    entries = {}
    for name, meta in state["old"].items():
        if name not in allowed:
            raise ValueError("Недопустимый путь восстановления")
        data = None
        if meta and "sha" in meta:
            if not re.fullmatch("[a-f0-9]{64}", meta["sha"]):
                raise ValueError("Неверный хеш")
            data = read_file(fd, meta["sha"])
            if sha(data) != meta["sha"]:
                raise OSError("Повреждена резервная копия")
        entries[name] = meta, data
    return entries, state["created"]


@contextlib.contextmanager
def directory_fd(storage, session):
    fd = os.open(session, FLAGS, dir_fd=storage)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise PermissionError("Не защищена контрольная точка")
        yield fd
    finally:
        os.close(fd)


def transact(root, project, files, restore=None, *, remove=False, check=None, target_version=None):
    area = ".backups/runtime" if project else "var/backups/updater1c-linux"
    desired = {key: (dict(uid=os.geteuid(), gid=os.getegid(), mode=mode, sha=sha(data)), data)
               for key, (data, mode) in files.items()}
    desired.update({key: (None, None) for key in SYSTEM[3:]})
    with directory(root, "opt") as lock, directory(project or root, area, create=True) as storage:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if project is None:
            st = os.fstat(storage)
            if st.st_uid != os.geteuid() or st.st_mode & 0o077:
                raise PermissionError("Хранилище должно принадлежать администратору с правами 0700")
        current = {key: snapshot(root, key) for key in desired}
        old_version = current[APP + "VERSION"]
        if old_version[0] and old_version[1] is None:
            raise ValueError("Ссылка вместо VERSION")
        version = (old_version[1] or files[APP + "VERSION"][0]).decode().strip()
        if not re.fullmatch(r"[a-zA-Z0-9.+-]{1,60}", version):
            raise ValueError("Неверная версия")
        if target_version and not restore and old_version[1] and version_key(version) > version_key(target_version):
            raise ValueError("Установлена более новая версия. Для возврата используйте --rollback.")
        if remove and target_version:
            for name, (data, _) in files.items():
                meta, actual = current[name]
                if meta and actual != data:
                    raise ValueError("Файл изменён. Проверьте установку перед удалением " + name)
        if restore and not re.fullmatch(r"[a-zA-Z0-9.+-]+-[a-f0-9]{16}", restore):
            raise ValueError("Укажите имя контрольной точки")
        if remove:
            desired = {k: (None, None) for k in desired}
        if restore:
            with directory_fd(storage, restore) as fd:
                verify(root, desired)
                entries, cleanup = reverse_entries(fd, set(desired))
                if not set(cleanup) <= {str(p) for n in desired for p in Path(n).parents if str(p) != "."}:
                    raise ValueError("Неверные каталоги отката")
                desired = entries
        else:
            cleanup = []
        changed = {}
        for name, (meta, data) in desired.items():
            was, original = current[name]
            if (meta is None and was is None) or (meta and was and all(was.get(k) == v for k, v in meta.items())):
                continue
            changed[name] = was, original
        if not changed:
            return ""
        created = []
        session = restore or ""
        delta = {name: pair[0] for name, pair in changed.items()}
        size = sum(len(data or b"") for _, data in desired.values())
        if shutil.disk_usage(root).free < size + 1048576:
            raise OSError("Недостаточно места для установки")
        if not restore and (any(delta.values()) or (project and root != Path("/"))):
            key = sha(json.dumps(delta, sort_keys=True).encode())[:16]
            session = next((n for n in os.listdir(storage)
                            if n.startswith(version+"-") and n.endswith("-"+key)), "")
            if session:
                with directory_fd(storage, session) as fd:
                    previous, created = reverse_entries(fd, set(desired))
                    if previous != changed:
                        raise ValueError("Не совпадает снимок")
            else:
                session = f"{version}-{datetime.datetime.now():%Y%m%d-%H%M%S}-{key}"
                if os.fstatvfs(storage).f_bavail * os.fstatvfs(storage).f_frsize < sum(
                        len(data or b"") for _, data in changed.values()) + 1048576:
                    raise OSError("Нет места для снимка")
                os.mkdir(session, 0o700, dir_fd=storage)
                with directory_fd(storage, session) as fd:
                    for meta, original in changed.values():
                        if original is not None:
                            save_blob(fd, meta["sha"], original)
                    state = {"old": delta, "created": []}
                    save_blob(fd, "state.json", json.dumps(state, sort_keys=True).encode())
                    if reverse_entries(fd, set(desired))[0] != changed:
                        raise OSError("Не удалось проверить снимок")
        try:
            apply(root, {name: desired[name] for name in changed}, created)
            verify(root, desired)
            if check and not remove and not restore:
                check()
            if created and session and not restore:
                with directory_fd(storage, session) as fd:
                    save_blob(fd, "state.json", json.dumps(
                        {"old": delta, "created": created}, sort_keys=True).encode())
            remove_empty(root, cleanup)
        except BaseException:
            apply(root, changed, [])
            remove_empty(root, created)
            raise
        return session


def load_payload(installer, expected):
    data = installer if isinstance(installer, bytes) else Path(installer).read_bytes().split(b"\n__PAYLOAD_BELOW__\n", 1)[1]
    if sha(data) != expected:
        raise ValueError("Повреждён payload")
    result = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for item in archive:
            if (not item.isfile() or not (item.name.startswith(APP) or item.name in SYSTEM[:3]
                    or re.fullmatch(r"usr/share/icons/hicolor/(16|24|32|48|64|128|512)x\1/apps/updater1c-linux.png", item.name))
                    or item.mode not in (0o644, 0o755) or str(Path(item.name)) != item.name
                    or ".." in Path(item.name).parts or item.name in result):
                raise ValueError("Лишний файл в payload")
            result[item.name] = (archive.extractfile(item).read(), item.mode)
    if not set(SYSTEM[:3] + (APP+"VERSION", APP+"gtk_port/updater1c_gtk.py")) <= result.keys():
        raise ValueError("Неполный payload")
    return result



import subprocess
import sys
import shutil
import pwd

DEPENDENCIES = ("python3-gi", "gir1.2-gtk-3.0", "python3-requests", "python3-secretstorage")
PYTHON = "/usr/bin/python3"
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "DEBIAN_FRONTEND": "noninteractive"}
TEST = "import gi, requests, secretstorage; gi.require_version('Gtk','3.0'); from gi.repository import Gtk"


def dependencies():
    return subprocess.run([PYTHON, "-IBc", TEST], env=ENV, capture_output=True).returncode == 0


def project_for_install(explicit):
    # Особый режим разработчика задаётся явно или предыдущей защищённой установкой.
    if explicit:
        base = Path(explicit)
        if not base.is_absolute() or base == Path("/") or Path("/opt") in (base, *base.parents):
            raise ValueError("Укажите абсолютный каталог проекта вне /opt")
    else:
        for user in pwd.getpwall():
            if user.pw_uid < 1000 or not user.pw_dir.startswith("/home/"):
                continue
            base = Path(user.pw_dir) / "projects/updater1c-linux"
            try:
                with directory(base, ".git"), directory(base, ".backups/runtime") as fd:
                    if any(re.fullmatch(r"1\.[0-9.]+-\d{8}-\d{6}-[a-f0-9]{16}", n)
                           and stat.S_ISDIR(os.stat(n, dir_fd=fd, follow_symlinks=False).st_mode)
                           and os.stat(n, dir_fd=fd, follow_symlinks=False).st_uid == 0
                           for n in os.listdir(fd)):
                        break
            except FileNotFoundError:
                continue
        else:
            return None
    with directory(base) as parent, directory(base, ".backups", create=True) as fd:
        st = os.fstat(fd)
        if st.st_mode & 0o077 or st.st_uid not in (0, os.fstat(parent).st_uid):
            raise PermissionError("Проверьте владельца и права 0700 каталога .backups")
    return base


def current_version():
    meta, blob = snapshot(Path("/"), APP+"VERSION")
    if meta and blob is None:
        raise ValueError("Недопустимая ссылка VERSION")
    return (blob or b"").decode().strip()


def version_key(value):
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-(test|rc)\.(\d+))?", value)
    if not match:
        raise ValueError("Неизвестная версия установленного приложения")
    return tuple(map(int, match.groups()[:3])) + ({"test": 0, "rc": 1, None: 2}[match[4]], int(match[5] or 0))


def options():
    p = argparse.ArgumentParser(prog="Обновлятор 1С Linux", usage="%(prog)s [параметры]")
    p.add_argument("--project-dir", type=Path)
    choice = p.add_mutually_exclusive_group()
    choice.add_argument("--rollback", metavar="СНИМОК")
    choice.add_argument("--verify", action="store_true")
    choice.add_argument("--remove", action="store_true")
    return p.parse_args()


def install(data, digest, packaged=False):
    args = options()
    files = load_payload(data, digest)
    if args.verify:
        print("Проверено файлов", len(files))
        return
    if os.geteuid():
        raise PermissionError("Требуются права администратора")
    os.umask(0o077)
    if not packaged:
        status = subprocess.run(["/usr/bin/dpkg-query", "-W", "-f=" + "$" + "{db:Status-Status}",
                                 "updater1c-linux"], env=ENV, capture_output=True)
        if status.stdout not in (b"", b"not-installed", b"config-files"):
            raise ValueError("Установлен пакет DEB. Обновляйте или удаляйте его через менеджер пакетов.")
    new = files[APP+"VERSION"][0].decode().strip()
    if not args.remove and not args.rollback and not dependencies():
        subprocess.run(["/usr/bin/apt-get", "-y", "--no-remove", "--no-install-recommends",
                        "install", *DEPENDENCIES], env=ENV, check=True)
        if not dependencies():
            raise RuntimeError("Не найдены зависимости GTK, requests или SecretStorage")
    def stop(*_):
        for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, signal.SIG_IGN)
        raise InterruptedError("Установка прервана")
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)

    def check():
        subprocess.run(["/usr/bin/bash", "-n", "/" + SYSTEM[0]], env=ENV, check=True)
        for name, (blob, _) in files.items():
            if name.endswith(".py"):
                compile(blob, name, "exec")
    project = project_for_install(args.project_dir)
    point = transact(Path("/"), project, files, args.rollback, remove=args.remove, check=check, target_version=new)
    for cmd in (["/usr/bin/gtk-update-icon-cache", "-qtf", "/usr/share/icons/hicolor"],
                ["/usr/bin/update-desktop-database", "/usr/share/applications"]):
        if Path(cmd[0]).is_file():
            subprocess.run(cmd, env=ENV, capture_output=True)
    print("Операция завершена.", "Контрольная точка " + point if point else "Снимок не требуется.")


def elevated(digest):
    try:
        install(sys.stdin.buffer.read(), digest)
    except Exception as exc:
        sys.exit("Ошибка установки. " + str(exc))
