#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
exec /usr/bin/python3 -I - <<'PY'
"""Для обоих архивов используются только объекты одного коммита."""
import ast
import gzip
import hashlib
import io
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile


def git(*args):
    return subprocess.check_output(["git", *args])


commit = git("rev-parse", "--verify", "HEAD").decode().strip()
files = git("ls-tree", "-r", "--name-only", commit).decode().splitlines()
if git("diff", "--name-only", commit, "--", "VERSION", "core", "gtk_port", "packaging",
       "assets", "make_updater1c_gtk_installer.sh", "README.md", "PROJECT_MANIFEST.txt", "CHANGELOG.md", "RELEASE_NOTES*.md", "ASSETS.md"):
    raise SystemExit("Зафиксируйте изменения перед сборкой")


def read(path):
    if path not in files:
        raise ValueError("Файл отсутствует в коммите " + path)
    return git("show", commit + ":" + path)


version = read("VERSION").decode().strip()
if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[a-z]+\.\d+)?", version):
    raise SystemExit("Недопустимый номер версии")
project = "updater1c-linux-" + version
notes = f"RELEASE_NOTES_v{version}.md"
base = Path.cwd()
for name in (".backups", ".backups/temp", "dist"):
    folder = base / name
    if folder.is_symlink():
        raise SystemExit("Недопустимая ссылка " + name)
    folder.mkdir(exist_ok=True, mode=0o700)
    info = folder.stat()
    if info.st_uid != os.getuid() or (name == ".backups" and info.st_mode & 0o077):
        raise SystemExit("Проверьте владельца и права " + name)
work = base / ".backups/temp"
manifest = read("PROJECT_MANIFEST.txt").decode().splitlines()
if ("Текущий релиз: " + version not in manifest or notes not in manifest
        or sorted(manifest[5:]) != sorted(files)):
    raise SystemExit("Сверьте состав проекта и версию в PROJECT_MANIFEST.txt")
source = {}
with tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", commit))) as archive:
    for item in archive:
        if item.isdir():
            continue
        path = item.name
        if not item.isfile() or any(part in path.split("/") for part in
               (".backups", "dist", "__pycache__", "venv", "backups")):
            raise ValueError("Недопустимый объект " + path)
        if re.search(r"(?i)(?:\.old(?:[.-]|$)|\.copy(?:[.-]|$)|\.bak|\.backup|\.before|\.orig|~$|\.pyc$|\.log$|\.v8i$|\.1cd$|\.cfu?$|\.dt$|\.zip$|\.run$)", path):
            raise ValueError("Не публикуется " + path)
        blob = archive.extractfile(item).read()
        if path.endswith(".py"):
            ast.parse(blob, path)
        source[path] = blob, 0o755 if item.mode & 0o111 else 0o644


def make_archive(entries):
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as tar:
            for name in sorted(entries):
                data, mode = entries[name]
                info = tarfile.TarInfo(name)
                info.mode, info.size = mode, len(data)
                tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def store(name, data, mode=0o644):
    path = base / "dist" / name
    if path.is_symlink() or (path.exists() and path.read_bytes() != data):
        raise FileExistsError("Артефакт с таким именем уже существует " + name)
    if path.exists():
        return
    with tempfile.NamedTemporaryFile(dir=work, prefix=version+"-", delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fchmod(tmp.fileno(), mode)
        os.fsync(tmp.fileno())
    try:
        os.link(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


app = "opt/updater1c-linux/"
desktop = "io.github.kerim.updater1clinux.desktop"
readme = read("README.md").decode()
current = next((line for line in read("CHANGELOG.md").decode().splitlines()
                if line.startswith("## ")), "")
if (not current.startswith("## " + version + " ") or
        not read(notes).decode().startswith("# Updater1C Linux " + version + "\n") or
        "**" + version + "**" not in readme.splitlines()[2] or notes not in readme or
        project + ".run" not in readme or
        "X-Updater1C-Version=" + version not in read("packaging/linux/" + desktop).decode().splitlines()):
    raise SystemExit("Сверьте номер версии в документации и системном ярлыке")
payload = {}
for path, (blob, mode) in source.items():
    if re.fullmatch(r"(core|gtk_port)/[A-Za-z0-9_]+\.py", path):
        payload[app+path] = blob, 0o644
for name in ("VERSION", "README.md", notes):
    payload[app+name] = read(name), 0o644
import shlex
import gi
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf
original = read("assets/updater1c.png")
if hashlib.sha256(original).hexdigest() != "eaab4f3e0c421305dc0c9689158ce6392e764fea4f8c1d7f36e27890d0a52348":
    raise ValueError("Изменён утверждённый оригинал иконки")
payload[app+"updater1c.png"] = original, 0o644
payload["usr/local/bin/updater1c-linux"] = read("packaging/linux/updater1c-linux"), 0o755
payload["usr/share/applications/"+desktop] = read("packaging/linux/"+desktop), 0o644
loader = GdkPixbuf.PixbufLoader.new_with_type("png")
loader.write(original)
loader.close()
for n in (16, 24, 32, 48, 64, 128, 256, 512):
    pix = loader.get_pixbuf().scale_simple(n, n, GdkPixbuf.InterpType.HYPER)
    payload[f"usr/share/icons/hicolor/{n}x{n}/apps/updater1c-linux.png"] = pix.save_to_bufferv("png", [], [])[1], 0o644
packed = make_archive(payload)
digest = hashlib.sha256(packed).hexdigest()
worker = read("packaging/linux/runtime_transaction.py").decode()
entry = worker + "\nelevated(" + repr(digest) + ")"
code = (worker + f"\nDIGEST={digest!r}\nWORKER={entry!r}\n"
        + read("packaging/linux/installer_gui.py").decode() + "\nsys.argv.pop(0)\nmain()")
header = f'''#!/bin/bash
# Updater1C Linux {version}
set -eu
test -x /usr/bin/python3 || {{ echo 'Установите пакет python3 или используйте пакет DEB.' >&2; exit 1; }}
exec /usr/bin/python3 -IBc {shlex.quote(code)} "$0" "$@"
__PAYLOAD_BELOW__
'''.encode()
subprocess.run(["bash", "-n"], input=header, check=True)
run = header + packed
deb_version = version.replace("-", "~", 1)
with tempfile.TemporaryDirectory(dir=work) as tmp:
    stage = Path(tmp)/"pkg"
    def put(name, data, mode=0o755):
        dest = stage/name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(mode)
    setup = "/usr/lib/updater1c-linux/setup.run"
    put(setup[1:], run)
    put("DEBIAN/control", f"""Package: updater1c-linux
Version: {deb_version}
Architecture: all
Maintainer: Updater1C Linux <Kerim09@users.noreply.github.com>
Section: utils
Priority: optional
Depends: bash, python3 (>= 3.10), python3-gi, gir1.2-gtk-3.0, python3-requests, python3-secretstorage
Description: Обновлятор 1С Linux
 Управление информационными базами и обновлениями 1С.
""".encode(), 0o644)
    for script, action, args in (("postinst","configure",""), ("prerm","remove"," --remove")):
        put("DEBIAN/"+script, f'#!/bin/sh\nset -eu\nif [ "$1" = {action} ]; then {setup}{args}; fi\n'.encode())
    for folder in (stage, *stage.rglob("*")):
        if folder.is_dir():
            folder.chmod(0o755)
    target = Path(tmp)/"package.deb"
    subprocess.run(["dpkg-deb","--root-owner-group","--build",str(stage),str(target)], check=True,
                   env=dict(os.environ, SOURCE_DATE_EPOCH=git("show","-s","--format=%ct",commit).decode().strip()))
    deb = target.read_bytes()
for name, data, mode in ((project+".run", run, 0o755),
                         (f"updater1c-linux_{version}_all.deb", deb, 0o644),
                         (project+"-source.tar.gz", make_archive(source), 0o644)):
    store(name, data, mode)
    sha = hashlib.sha256(data).hexdigest()
    store(name+".sha256", f"{sha}  {name}\n".encode())
    print(sha, name)
store(notes, read(notes))
print("Commit", commit)
PY
