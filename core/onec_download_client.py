"""HTTP-сессия для файлов обновлений портала 1С."""

from __future__ import annotations

import base64
import re
import socket
import threading
import weakref
from urllib.parse import parse_qs, urljoin, urlparse


def check_cancelled(cancelled):
    if cancelled and cancelled():
        raise RuntimeError("Загрузка отменена") from None


class DownloadCancel(threading.Event):
    """Сигнал одной очереди. Закрывает чтение только её собственных соединений."""

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self._sockets = weakref.WeakSet()

    def __call__(self):
        return self.is_set()

    def set(self):
        with self._lock:
            if self.is_set():
                return
            super().set()
            for sock in list(self._sockets):
                try:
                    # close() ответа из GTK мог бы ждать блокировки читателя.
                    # shutdown будит читателя, сам ответ закрывает рабочий поток.
                    socket.socket.shutdown(sock, socket.SHUT_RDWR)
                except OSError:
                    pass

    def bind(self, session):
        """Подключается к новой приватной requests.Session до первого запроса."""
        check_cancelled(self)
        manager = session.get_adapter("https://").poolmanager
        pool = manager.pool_classes_by_scheme["https"]
        cancel = self

        class Connection(pool.ConnectionCls):
            def connect(self):
                check_cancelled(cancel)
                super().connect()
                with cancel._lock:
                    if cancel.is_set():
                        self.close()
                        check_cancelled(cancel)
                    cancel._sockets.add(self.sock)

            def request(self, *args, **kwargs):
                check_cancelled(cancel)
                return super().request(*args, **kwargs)

        class Pool(pool):
            ConnectionCls = Connection

        # У urllib3 словарь по умолчанию общий для всех менеджеров процесса.
        manager.pool_classes_by_scheme = {**manager.pool_classes_by_scheme, "https": Pool}


class OneCDownloadSession:
    """Скачивает UpdateFileUrl с безопасной Basic-авторизацией.

    update-api возвращает готовый файловый URL вида:

        https://dlXX.1c.ru/public/file/tmplts/get/<uuid>

    Этот URL не подменяется на /public/file/get/.

    Basic credentials передаются повторно при HTTPS-редиректах
    только на доверенные домены 1С. При переходе на внешний CDN
    Authorization туда не передаётся.
    """

    REDIRECT_STATUSES = {
        301,
        302,
        303,
        307,
        308,
    }

    MAX_REDIRECTS = 10

    def __init__(self, login: str, password: str, session=None, *, catalog=None):
        self.catalog = catalog
        if catalog is not None:
            session = catalog.session
        if session is None:
            try:
                import requests
            except Exception as exc:
                raise RuntimeError(
                    "Для загрузок 1С нужен пакет python3-requests."
                ) from exc

            session = requests.Session()

        self.login = str(login or "").strip()
        self.password = str(password or "")
        self.session = session
        self.session.trust_env = False
        self.session.auth = None
        for key in list(self.session.headers):
            if key.lower() in ("authorization", "cookie"):
                self.session.headers.pop(key)

        self.session.headers.update(
            {
                "User-Agent": "1C+Enterprise/8.3",
                "Accept": "*/*",
            }
        )

    @staticmethod
    def _host(url: str) -> str:
        try:
            return (
                urlparse(str(url or "")).hostname
                or ""
            ).lower().rstrip(".")
        except Exception:
            return ""

    @classmethod
    def _is_1c_host(cls, url: str) -> bool:
        host = cls._host(url)

        return (host in ("downloads.v8.1c.ru", "releases.1c.ru")
                or bool(re.fullmatch(r"dl[0-9]+\.1c\.ru", host)))

    @staticmethod
    def _is_https(url: str) -> bool:
        try:
            u = urlparse(str(url or ""))
            return (u.scheme == "https" and bool(u.hostname) and u.username is None
                    and bool(re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", u.hostname))
                    and u.port in (None, 443) and "\\" not in url)
        except Exception:
            return False

    def _require_credentials(self) -> None:
        if not self.login or not self.password:
            raise RuntimeError(
                "Не заполнены логин и пароль ИТС."
            )

    def _authorization_header(self) -> str:
        token = base64.b64encode(
            f"{self.login}:{self.password}".encode("utf-8")
        ).decode("ascii")

        return f"Basic {token}"

    def get(
        self,
        url: str,
        *,
        stream: bool = True,
        timeout: int = 180,
    ):
        self._require_credentials()

        current_url = str(url or "").strip()

        if not self._is_https(current_url):
            raise RuntimeError(
                f"Файловый URL 1С должен использовать HTTPS"
            )

        if not self._is_1c_host(current_url):
            raise RuntimeError(
                f"Начальный файловый URL не относится к 1С"
            )

        auth_header = self._authorization_header()

        trusted = True
        origin = self._host(current_url)
        submitted = False
        for redirect_no in range(self.MAX_REDIRECTS + 1):
            request_headers = {}

            if self.catalog:
                # Вход на файловый узел продолжает сеанс каталога. Пароль здесь
                # не нужен. Не передаём cookies за пределы двух точных адресов.
                parsed = urlparse(current_url)
                if parsed.netloc == "login.1c.ru":
                    if (parsed.path != "/login" or parse_qs(parsed.query, keep_blank_values=True)
                            != {"service": [f"https://{origin}/public/security_check"]}):
                        raise RuntimeError("Недопустимая служба входа для загрузки")
                elif parsed.netloc != origin:
                    raise RuntimeError("Неизвестный узел выдачи дистрибутива")
            else:
                trusted = trusted and self._is_1c_host(current_url)
                if trusted:
                    request_headers["Authorization"] = auth_header
                else:
                    request_headers["Cookie"] = ""
            try:
                response = self.session.get(
                    current_url, headers=request_headers, timeout=timeout,
                    stream=stream, allow_redirects=False)
            except Exception as exc:
                if isinstance(exc, (TimeoutError, ConnectionError)) or type(exc).__name__ in (
                        "ConnectionError", "ReadTimeout", "ConnectTimeout", "Timeout"):
                    raise ConnectionError("Связь с файловым сервисом прервана") from None
                raise RuntimeError(f"Передача файла: {type(exc).__name__}") from None

            status = int(
                getattr(response, "status_code", 0)
                or 0
            )

            if status not in self.REDIRECT_STATUSES:
                if self.catalog and parsed.netloc == "login.1c.ru":
                    if submitted or status != 200 or "html" not in response.headers.get("Content-Type", "").lower():
                        response.close()
                        raise RuntimeError(f"Вход на файловый сервер не подтверждён (HTTP {status})")
                    current_url = self.catalog.login_redirect(response, origin)
                    submitted = True
                    continue
                return response

            location = str(
                getattr(response, "headers", {}).get(
                    "Location",
                    "",
                )
                or ""
            ).strip()

            if not location:
                try:
                    response.close()
                finally:
                    raise RuntimeError(
                        "Файловый сервер 1С вернул "
                        f"HTTP {status} без Location."
                    )

            next_url = urljoin(
                current_url,
                location,
            )

            if not self._is_https(next_url):
                try:
                    response.close()
                finally:
                    raise RuntimeError(
                        "Файловый сервер пытается выполнить "
                        "небезопасный redirect"
                    )

            response.close()
            current_url = next_url

        raise RuntimeError(
            "Слишком много HTTP-редиректов "
            "при загрузке файла 1С."
        )


def _check_path(name):
    from pathlib import PurePosixPath
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or ":" in name or "\x00" in name:
        raise RuntimeError("Небезопасный путь в архиве")


def validate_distribution(path, filename=None, *, cancelled=None):
    """Проверяем целостность контейнера до передачи обновлятору."""
    import tarfile
    import zipfile
    import stat
    import shutil

    name = str(filename or path.name).lower()
    with path.open("rb") as stream:
        start = stream.read(1024)
    if not start or start.lstrip(b"\xef\xbb\xbf \t\r\n").startswith((b"<html", b"<!", b"<?")):
        raise RuntimeError("Вместо файла получена страница или пустой ответ")
    limit = shutil.disk_usage(path.parent).free
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                if not archive.infolist():
                    raise RuntimeError("Пустой архив")
                for entry in archive.infolist():
                    check_cancelled(cancelled)
                    _check_path(entry.filename)
                    if stat.S_ISLNK(entry.external_attr >> 16):
                        raise RuntimeError("Ссылка в архиве")
                    limit -= entry.file_size
                    if limit < 0:
                        raise RuntimeError("Недостаточно места для распаковки")
                    # ZipExtFile проверяет CRC при чтении до конца.
                    with archive.open(entry) as stream:
                        while stream.read(1024 * 1024):
                            check_cancelled(cancelled)
            return "zip"
        if name.endswith((".tar", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2")):
            count = 0
            with tarfile.open(path, "r:*") as archive:
                for entry in archive:
                    check_cancelled(cancelled)
                    _check_path(entry.name)
                    if entry.isdir():
                        continue
                    if not entry.isfile():
                        raise RuntimeError("Недопустимый тип файла в архиве")
                    limit -= entry.size
                    if limit < 0:
                        raise RuntimeError("Недостаточно места для распаковки")
                    with archive.extractfile(entry) as stream:
                        while stream.read(1024 * 1024):
                            check_cancelled(cancelled)
                    count += 1
            if count:
                if start.startswith(b"\x1f\x8b"):
                    import gzip
                    with gzip.open(path) as stream:
                        while stream.read(1024 * 1024):
                            check_cancelled(cancelled)
                return "tar"
    except (EOFError, tarfile.TarError, zipfile.BadZipFile, OSError):
        raise RuntimeError("Повреждён архив дистрибутива") from None
    if len(start) == 1024:
        if name.endswith(".cf") and start.startswith(b"\xff\xff\xff\x7f"):
            return "cf"
        if name.endswith(".cfu") and start[:2] in (b"\x3c\xdd", b"\xec\x7d", b"\x3c\xdc", b"\xff\xff"):
            return "cfu"
        if name.endswith(".run") and start.startswith((b"\x7fELF", b"#!/")):
            return "run"
        if name.endswith(".deb") and start.startswith(b"!<arch>\ndebian-binary"):
            return "deb"
        if name.endswith(".rpm") and start.startswith(b"\xed\xab\xee\xdb"):
            return "rpm"
    raise RuntimeError("Неизвестный формат или неполный файл дистрибутива")


def verify_update(path, item, *, transferred=False, cancelled=None):
    """У 1С size измеряет передачу, а hashSum принадлежит CFU внутри ZIP."""
    import hashlib
    import zipfile

    name = str(item.get("updateFileName") or item.get("fileName") or path.name)
    kind = validate_distribution(path, name, cancelled=cancelled)
    if transferred and item.get("size") is not None:
        if not str(item["size"]).isdigit() or int(item["size"]) != path.stat().st_size:
            raise RuntimeError("Размер обновления не совпал с данными сервиса 1С")
    if transferred and str(item.get("updateFileFormat") or "").upper() == "ZIP" and kind != "zip":
        raise RuntimeError("Сервис 1С ожидал ZIP-архив")

    def verify(stream):
        if not item.get("hashSum"):
            return
        try:
            expected = base64.b64decode(item["hashSum"], validate=True)
        except (TypeError, ValueError):
            raise RuntimeError("Некорректная сумма hashSum от 1С") from None
        # Формат поля hashSum задаёт 1С. Эта проверка не заменяет подпись.
        if len(expected) != 16:
            raise RuntimeError("Неизвестный формат hashSum от 1С")
        digest = hashlib.md5(usedforsecurity=False)
        while chunk := stream.read(1024 * 1024):
            check_cancelled(cancelled)
            digest.update(chunk)
        if digest.digest() != expected:
            raise RuntimeError("Не совпадает контрольная сумма файла обновления 1С")

    if kind == "zip":
        with zipfile.ZipFile(path) as archive:
            matches = [info for info in archive.infolist()
                       if info.filename.replace("\\", "/").split("/")[-1] == name]
            if len(matches) != 1:
                raise RuntimeError("В архиве нет однозначного файла обновления")
            with archive.open(matches[0]) as stream:
                verify(stream)
    else:
        with path.open("rb") as stream:
            verify(stream)


def save_verified(fetch, dest, *, expected="", cancelled=None, progress=None, update=None):
    import hashlib
    import shutil
    import os
    from pathlib import Path
    import tempfile
    import time

    check_cancelled(cancelled)
    dest = Path(dest)
    if dest.is_symlink() or dest.parent.resolve() != dest.parent.absolute():
        raise ValueError("Недопустимая ссылка в пути назначения")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if expected and not re.fullmatch(r"(?:[a-fA-F0-9]{64}|[a-fA-F0-9]{128})", expected):
        raise ValueError("Недопустимая контрольная сумма")
    algorithm = "sha512" if len(expected) == 128 else "sha256"
    if dest.exists():
        if expected and dest.is_file():
            digest = hashlib.new(algorithm)
            with dest.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    check_cancelled(cancelled)
                    digest.update(chunk)
            if digest.hexdigest() == expected.lower():
                validate_distribution(dest, cancelled=cancelled)
                check_cancelled(cancelled)
                return dest
        raise FileExistsError("Файл уже существует, совпадение не подтверждено")
    for attempt in range(2):
        response = temp = None
        try:
            check_cancelled(cancelled)
            response = fetch()
            check_cancelled(cancelled)
            status = response.status_code
            if status != 200:
                if status in (500, 502, 503, 504) and not attempt:
                    time.sleep(0.2)
                    continue
                raise RuntimeError(f"Файловый сервис: HTTP {status}")
            headers = response.headers
            if "html" in headers.get("Content-Type", "").lower():
                raise RuntimeError("Вместо файла получена страница авторизации")
            length = int(headers.get("Content-Length", 0)) if not headers.get("Content-Encoding") else 0
            if length < 0 or length > shutil.disk_usage(dest.parent).free:
                raise RuntimeError("Недостаточно места для скачивания файла")
            digest = hashlib.new(algorithm)
            size = 0
            with tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".part", delete=False) as out:
                temp = Path(out.name)
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    check_cancelled(cancelled)
                    out.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                    if progress:
                        progress(min(99, size * 100 // length) if length else 0, size, length, "Загрузка")
                    check_cancelled(cancelled)
                out.flush()
                os.fsync(out.fileno())
            check_cancelled(cancelled)
            if length and size != length:
                if attempt:
                    raise RuntimeError("Обрыв передачи файла")
                continue
            if expected and digest.hexdigest() != expected.lower():
                raise RuntimeError(f"Не совпадает SHA-{digest.digest_size * 8} дистрибутива")
            if update is not None:
                verify_update(temp, update, transferred=True, cancelled=cancelled)
            else:
                validate_distribution(temp, dest.name, cancelled=cancelled)
            check_cancelled(cancelled)
            # Публикуем только готовый файл. Жёсткая ссылка не заменит
            # пользовательский файл, созданный параллельно во время передачи.
            with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".verified-") as folder:
                ready = Path(folder) / dest.name
                os.replace(temp, ready)
                temp = None
                check_cancelled(cancelled)
                os.link(ready, dest)
            return dest
        except (TimeoutError, ConnectionError) as error:
            check_cancelled(cancelled)
            if attempt:
                raise RuntimeError(f"Передача файла: {type(error).__name__}") from None
        except (RuntimeError, OSError) as error:
            check_cancelled(cancelled)
            if type(error).__module__.startswith("requests."):
                if not attempt:
                    continue
                raise RuntimeError(f"Передача файла: {type(error).__name__}") from None
            raise
        except Exception as error:
            check_cancelled(cancelled)
            if attempt:
                raise RuntimeError(f"Передача файла: {type(error).__name__}") from None
        finally:
            try:
                if response is not None:
                    response.close()
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
