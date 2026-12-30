"""HTTP-сессия для файлов обновлений портала 1С."""

from __future__ import annotations

import base64
import re
from urllib.parse import urljoin, urlparse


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

    def __init__(self, login: str, password: str, session=None):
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
        for redirect_no in range(self.MAX_REDIRECTS + 1):
            request_headers = {}

            #
            # Ключевой момент:
            # ITS credentials никогда не уходят на внешний CDN.
            #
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


def validate_distribution(path, filename=None):
    """Check container integrity before exposing a file to the updater."""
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
                    _check_path(entry.filename)
                    if stat.S_ISLNK(entry.external_attr >> 16):
                        raise RuntimeError("Ссылка в архиве")
                    limit -= entry.file_size
                    if limit < 0:
                        raise RuntimeError("Недостаточно места для распаковки")
                if archive.testzip() is not None:
                    raise RuntimeError("Неверная CRC архива")
            return "zip"
        if name.endswith((".tar", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2")):
            count = 0
            with tarfile.open(path, "r:*") as archive:
                for entry in archive:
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
                            pass
                    count += 1
            if count:
                if start.startswith(b"\x1f\x8b"):
                    import gzip
                    with gzip.open(path) as stream:
                        while stream.read(1024 * 1024):
                            pass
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


def save_verified(fetch, dest, *, expected="", cancelled=None, progress=None):
    import hashlib
    import os
    from pathlib import Path
    import tempfile
    import time

    dest = Path(dest)
    if dest.is_symlink() or dest.parent.resolve() != dest.parent.absolute():
        raise ValueError("Недопустимая ссылка в пути назначения")
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(2):
        response = temp = None
        try:
            if cancelled and cancelled():
                raise RuntimeError("Загрузка отменена")
            response = fetch()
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
            digest = hashlib.sha256()
            size = 0
            with tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".part", delete=False) as out:
                temp = Path(out.name)
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if cancelled and cancelled():
                        raise RuntimeError("Загрузка отменена")
                    out.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                    if progress:
                        progress(min(99, size * 100 // length) if length else 0, size, length, "Загрузка")
                out.flush()
                os.fsync(out.fileno())
            if length and size != length:
                if attempt:
                    raise RuntimeError("Обрыв передачи файла")
                continue
            if expected and digest.hexdigest() != expected.lower():
                raise RuntimeError("Не совпадает SHA-256 дистрибутива")
            validate_distribution(temp, dest.name)
            if cancelled and cancelled():
                raise RuntimeError("Загрузка отменена")
            os.replace(temp, dest)
            temp = None
            return dest
        except (TimeoutError, ConnectionError) as error:
            if attempt:
                raise RuntimeError(f"Передача файла: {type(error).__name__}") from None
        except (RuntimeError, OSError) as error:
            if type(error).__module__.startswith("requests."):
                if not attempt:
                    continue
                raise RuntimeError(f"Передача файла: {type(error).__name__}") from None
            raise
        except Exception as error:
            if attempt:
                raise RuntimeError(f"Передача файла: {type(error).__name__}") from None
        finally:
            if response is not None:
                response.close()
            if temp is not None:
                temp.unlink(missing_ok=True)
