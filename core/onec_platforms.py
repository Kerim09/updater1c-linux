"""Проверка состава платформы Linux без запуска кода клиента 1С."""

from dataclasses import dataclass
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
from threading import Lock
import time


AVAILABLE = "AVAILABLE"
UNAVAILABLE = "UNAVAILABLE"
INCOMPLETE = "INCOMPLETE"
BROKEN = "BROKEN"
UNKNOWN = "UNKNOWN"

# Модули, наблюдавшиеся у клиентов Linux 8.3 и 8.5 при загрузке.
# ld.so --list у самого клиента не показывает библиотеки, открываемые позже.
THIN = ("1cv8c", "mngcln.so", "mngcore.so")
FILE = ("vrsbase.so", "backend.so", "filedb.so", "rclient.so", "mngbase.so")
# Полный клиент загружает локальные компоненты и при подключении через /S.
FULL = ("1cv8", "frntend.so", "mngcore.so", "dsgncmd.so", "dsgnfrm.so") + FILE
DESIGNER = FULL + ("config.so", "mngdsgn.so")
CLIENTS = ("1cv8", "1cv8c")
_LOADER = {
    (62, 2): (("x86_64", "amd64"), "/lib64/ld-linux-x86-64.so.2"),
    (3, 1): (("i386", "i686", "x86_64", "amd64"), "/lib/ld-linux.so.2"),
    (183, 2): (("aarch64", "arm64"), "/lib/ld-linux-aarch64.so.1"),
}


@dataclass(frozen=True)
class Capability:
    state: str
    reason: str = ""

    @property
    def available(self):
        return self.state == AVAILABLE


@dataclass(frozen=True)
class Installation:
    directory: Path
    thin: Capability
    full: Capability
    thin_file: Capability
    designer: Capability

    @property
    def version(self):
        return self.directory.name

    @property
    def maintenance(self):
        return self.designer

    def for_operation(self, executable, kind, mode):
        if mode == "DESIGNER":
            if executable == "1cv8" and kind in ("file", "server"):
                return self.designer
        elif mode == "ENTERPRISE":
            if executable == "1cv8c":
                if kind == "file":
                    return self.thin_file
                if kind in ("server", "web"):
                    return self.thin
            if executable == "1cv8" and kind in ("file", "server"):
                return self.full
        return Capability(UNAVAILABLE, "неподходящий тип клиента или подключения")

    def summary(self):
        labels = []
        if self.full.available:
            labels.append("Полный клиент")
        if self.thin.available:
            labels.append("Тонкий клиент" if self.full.available else "Только тонкий клиент")
            labels.append("файловый режим доступен" if self.thin_file.available
                          else "без файлового режима (" + self.thin_file.reason + ")")
        if self.designer.available:
            labels.append("Конфигуратор")
        for check in (self.full, self.thin, self.designer):
            if not check.available and check.state != UNAVAILABLE and not any(
                    check.reason in label for label in labels):
                labels.append(check.reason)
        if not labels:
            return "Нет установленного клиента"
        if any(x.state in (BROKEN, INCOMPLETE, UNKNOWN) for x in
               (self.full, self.thin, self.designer)):
            labels.insert(0, "Неполная установка")
        return ", ".join(labels)


def _stamp(path):
    try:
        s = path.stat()
        return (s.st_dev, s.st_ino, s.st_size, s.st_mode, s.st_mtime_ns, s.st_ctime_ns)
    except OSError:
        return None


def _has_version(stream, version):
    # Ищем самостоятельный номер сборки, не префикс другой версии.
    marker = version.encode("ascii")
    tail = b""
    while True:
        chunk = stream.read(512 * 1024)
        data = tail + chunk
        pos = data.find(marker)
        while pos >= 0:
            end = pos + len(marker)
            if (pos and data[pos - 1] not in b"0123456789." and end < len(data)
                    and data[end] not in b"0123456789."):
                return True
            pos = data.find(marker, pos + 1)
        if not chunk:
            return False
        tail = data[-len(marker)-1:]


def _probe(path, watched):
    name = path.name
    directory = path.parent
    client = name in CLIENTS
    try:
        stamp = watched[path] = _stamp(path)
        if stamp is None and not path.is_symlink():
            return Capability(UNAVAILABLE if client else INCOMPLETE, "нет " + name)
        if not stamp or not stat.S_ISREG(stamp[3]) or path.resolve(strict=True).parent != directory:
            return Capability(BROKEN, "неверный файл или ссылка " + name)
        if client and path.is_symlink() and path.resolve().name != name:
            return Capability(BROKEN, "ссылка подменяет клиент " + name)
        if not os.access(path, os.R_OK | (os.X_OK if client else 0)):
            return Capability(BROKEN, "недостаточно прав для " + name)
        with path.open("rb") as stream:
            header = stream.read(20)
            if (len(header) != 20 or header[:4] != b"\x7fELF" or header[5] != 1
                    or int.from_bytes(header[16:18], "little") not in ((2, 3) if client else (3,))):
                return Capability(BROKEN, "неверный формат ELF у " + name)
            key = int.from_bytes(header[18:20], "little"), header[4]
            machines, loader = _LOADER.get(key, ((), ""))
            if platform.machine().lower() not in machines:
                return Capability(BROKEN, "неподдерживаемая архитектура " + name)
            if not _has_version(stream, directory.name):
                return Capability(UNKNOWN, "не подтверждена версия " + name)
        watched[Path(loader)] = _stamp(Path(loader))
        result = subprocess.run([loader, "--list", str(path)], capture_output=True,
                                timeout=3, env=dict(os.environ, LC_ALL="C"))
        if result.returncode or b"not found" in result.stdout:
            missing = re.search(rb"libraries: ([\w.+-]+\.so[\w.-]*):", result.stderr)
            detail = " — " + missing[1].decode("ascii") if missing else ""
            return Capability(BROKEN, "не загружаются зависимости " + name + detail)
        for match in re.finditer(rb"(?m)^\s*(?:\S+ => )?(/[^\n]+?) \(0x", result.stdout):
            dep = Path(os.fsdecode(match[1]))
            if dep in watched:
                continue
            target = dep.resolve(strict=True)
            if (target.parent != directory and
                    (dep.parent == directory or (target.parent / "1cv8").is_file()
                     or (target.parent / "1cv8c").is_file()
                     or re.fullmatch(r"\d+(?:\.\d+){2,4}", target.parent.name))):
                return Capability(BROKEN, "зависимость из другой установки " + dep.name)
            watched[dep] = _stamp(dep)
        return Capability(AVAILABLE)
    except (OSError, RuntimeError, subprocess.SubprocessError, UnicodeError):
        return Capability(UNKNOWN, "не удалось проверить " + name)


_cache = {}
_lock = Lock()


def refresh():
    with _lock:
        _cache.clear()


def inspect_installation(path):
    """Отслеживаем изменения проверенных файлов, каталогов и разрешённых ld.so путей."""
    path = Path(path)
    unknown = Capability(UNKNOWN, "не удалось определить каталог версии")
    try:
        directory = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return Installation(path, unknown, unknown, unknown, unknown)
    if directory.name != path.name or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,4}", directory.name):
        return Installation(path, unknown, unknown, unknown, unknown)

    key = (directory, os.getenv("LD_LIBRARY_PATH"), os.getenv("LD_PRELOAD"))
    with _lock:
        entry = _cache.get(key)
    if entry:
        deadline, watched, result = entry
        if time.monotonic() < deadline and all(_stamp(p) == s for p, s in watched.items()):
            return result

    watched = {directory: _stamp(directory), Path("/etc/ld.so.cache"): _stamp(Path("/etc/ld.so.cache"))}
    checks = {}

    def require(names):
        for name in names:
            if name not in checks:
                checks[name] = _probe(directory / name, watched)
            if not checks[name].available:
                return checks[name]
        return Capability(AVAILABLE)

    result = Installation(directory, require(THIN), require(FULL), require(THIN + FILE),
                          require(DESIGNER))
    if any(_stamp(p) != s for p, s in watched.items()):
        changed = Capability(UNKNOWN, "состав изменился во время проверки, повторите поиск")
        return Installation(directory, changed, changed, changed, changed)
    lifetime = 5 if any(c.state in (BROKEN, UNKNOWN) for c in checks.values()) else 300
    with _lock:
        if len(_cache) >= 128:
            _cache.clear()
        _cache[key] = time.monotonic() + lifetime, watched, result
    return result
