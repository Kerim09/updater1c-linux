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


def transact(root, project, files, restore=None):
    desired = {key: (dict(uid=os.geteuid(), gid=os.getegid(), mode=mode, sha=sha(data)), data)
               for key, (data, mode) in files.items()}
    desired.update({key: (None, None) for key in SYSTEM[3:]})
    with directory(root, "opt") as lock, directory(project, ".backups/runtime", create=True) as storage:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = {key: snapshot(root, key) for key in desired}
        old_version = current[APP + "VERSION"]
        if old_version[0] and old_version[1] is None:
            raise ValueError("Ссылка вместо VERSION")
        version = (old_version[1] or files[APP + "VERSION"][0]).decode().strip()
        if not re.fullmatch(r"[a-zA-Z0-9.+-]{1,60}", version):
            raise ValueError("Неверная версия")
        if restore and not re.fullmatch(r"[a-zA-Z0-9.+-]+-[a-f0-9]{16}", restore):
            raise ValueError("Укажите имя контрольной точки")
        session = restore or f"{version}-{datetime.datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(8)}"
        if not restore:
            os.mkdir(session, 0o700, dir_fd=storage)
        with contextlib.ExitStack() as stack:
            fd = os.open(session, FLAGS, dir_fd=storage)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise PermissionError("Не защищена контрольная точка")
            cleanup = []
            if restore:
                verify(root, desired)
                desired, cleanup = reverse_entries(fd, set(desired))
            changed = {}
            for name, (meta, data) in desired.items():
                was, original = current[name]
                if (meta is None and was is None) or (meta and was and all(was.get(k) == v for k, v in meta.items())):
                    continue
                changed[name] = was, original
                if not restore and original is not None:
                    save_blob(fd, was["sha"], original)
            created = []
            def record():
                state = {"old": {name: pair[0] for name, pair in changed.items()}, "created": created}
                save_blob(fd, "state.json", json.dumps(state, sort_keys=True).encode())
            if not restore:
                record()
            try:
                apply(root, {name: desired[name] for name in changed}, created)
                verify(root, desired)
                if not restore:
                    record()
                remove_empty(root, cleanup)
            except BaseException:
                apply(root, changed, [])
                remove_empty(root, created)
                raise
            return session


def load_payload(installer, expected):
    data = Path(installer).read_bytes().split(b"\n__PAYLOAD_BELOW__\n", 1)[1]
    if sha(data) != expected:
        raise ValueError("Повреждён payload")
    result = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for item in archive:
            if (not item.isfile() or not (item.name.startswith(APP) or item.name in SYSTEM[:3])
                    or ".." in Path(item.name).parts or item.name in result):
                raise ValueError("Лишний файл в payload")
            result[item.name] = (archive.extractfile(item).read(), item.mode)
    if not set(SYSTEM[:3] + (APP+"VERSION", APP+"gtk_port/updater1c_gtk.py")) <= result.keys():
        raise ValueError("Неполный payload")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("installer")
    parser.add_argument("digest")
    parser.add_argument("--project-dir", type=Path)
    parser.add_argument("--rollback")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    files = load_payload(args.installer, args.digest)
    if args.verify:
        print("Проверено файлов", len(files))
        return
    if os.geteuid() != 0:
        parser.error("Установку выполняет администратор")
    if not args.rollback:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        import requests
        import secretstorage
    project = args.project_dir
    if project is None:
        package = Path(args.installer).absolute()
        if package.parent.name != "dist":
            parser.error("Укажите --project-dir")
        project = package.parent.parent
    if not project.is_absolute() or project == Path("/") or Path("/opt") in [project, *project.parents]:
        parser.error("Укажите каталог проекта вне /opt")
    with directory(project, ".backups", create=True) as private:
        if os.fstat(private).st_mode & 0o077:
            parser.error("Нужны права 0700 на .backups")
    def stop(*_):
        raise InterruptedError("Установка прервана")
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    session = transact(Path("/"), project, files, args.rollback)
    print("Откат выполнен" if args.rollback else "Контрольная точка", session)
