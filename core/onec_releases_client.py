"""Минимальный GTK-совместимый клиент каталога releases.1c.ru.

Модуль намеренно не импортирует Qt и не зависит от ``main.py``. Он отвечает
только за ticket-авторизацию, получение версий и списка файлов релиза.
Скачивание выполняется отдельным кодом GTK, который умеет проверять HTML,
Content-Disposition, размер и временный ``.part``-файл.
"""

from __future__ import annotations

import base64
import html
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlparse


def _application_version() -> str:
    try:
        version_file = Path(__file__).resolve().parents[1] / "VERSION"
        version = version_file.read_text(encoding="utf-8").strip()
        if version:
            return version
    except Exception:
        pass
    return "unknown"


class OneCReleasesClient:
    BASE_URL = "https://releases.1c.ru"
    LOGIN_URL = "https://login.1c.ru"

    def __init__(self, login: str = "", password: str = "", project_nick: str = "Platform83"):
        try:
            import requests
        except Exception as exc:  # pragma: no cover - зависит от системы
            raise RuntimeError("Для загрузок 1С нужен пакет python3-requests.") from exc

        self.login = str(login or "").strip()
        self.password = str(password or "")
        self.project_nick = str(project_nick or "Platform83")
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({
            "User-Agent": f"updater1c-linux/{_application_version()}",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        })
        self._authenticated = False
        self._version_links: dict[str, str] = {}

    def _require_credentials(self) -> None:
        if not self.login or not self.password:
            raise RuntimeError("Не заполнены логин и пароль ИТС.")

    def _absolute(self, value: str) -> str:
        return urljoin(self.BASE_URL + "/", str(value or ""))

    @staticmethod
    def _is_login_page(response, body: str = "") -> bool:
        final_url = str(getattr(response, "url", "") or "").lower()
        low = str(body or "").lower()
        return (
            "login.1c.ru/login" in final_url
            or ("login.1c.ru" in final_url and "ticket/auth" not in final_url)
            or "login.1c.ru/login" in low
            or ("логин" in low and "пароль" in low and "releases.1c.ru" not in low)
        )

    def _auth(self):
        # requests uses Latin-1 for tuples. The portal also accepts UTF-8.
        if (self.login + self.password).isascii():
            return (self.login, self.password)
        token = base64.b64encode(f"{self.login}:{self.password}".encode()).decode()
        def attach(request):
            request.headers["Authorization"] = "Basic " + token
            return request
        return attach

    @staticmethod
    def _check_origin(url, hosts=("releases.1c.ru",)):
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.netloc.lower() not in hosts or "\\" in url:
            raise RuntimeError("Недопустимый адрес сервиса 1С")

    def _get_ticket(self, service_nick: str) -> str:
        self._require_credentials()
        try:
            response = self.session.post(
                self.LOGIN_URL + "/rest/public/ticket/get", auth=self._auth(),
                headers={"Content-Type": "application/json"},
                data=json.dumps({"login": self.login, "password": self.password,
                                 "serviceNick": service_nick}, ensure_ascii=False).encode(),
                timeout=45, allow_redirects=False)
        except Exception as exc:
            raise RuntimeError(f"ticket/get: {type(exc).__name__}") from None
        if response.status_code != 200:
            raise RuntimeError(f"ticket/get: HTTP {response.status_code}")
        try:
            data = response.json()
            ticket = data.get("ticket") or data.get("Ticket") or data.get("token")
        except (ValueError, AttributeError):
            ticket = None
        if not ticket:
            raise RuntimeError("Сервис не выдал билет доступа к каталогу.")
        return str(ticket)

    def _request(self, url, *, stream=False, auth=True):
        for _ in range(10):
            self._check_origin(url, ("releases.1c.ru", "login.1c.ru"))
            try:
                response = self.session.get(
                    url, auth=self._auth() if auth else None, timeout=90,
                    allow_redirects=False, stream=stream)
            except Exception as exc:
                raise RuntimeError(f"Каталог 1С: {type(exc).__name__}") from None
            if response.status_code not in (301, 302, 303, 307, 308):
                return response
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise RuntimeError("Пустой переход каталога")
            url = urljoin(url, location)
            auth = False
        raise RuntimeError("Слишком много перенаправлений в каталоге")

    def _activate_ticket(self, service_url: str) -> None:
        self._check_origin(service_url)
        ticket = self._get_ticket("releases.1c.ru")
        response = self._request(self.LOGIN_URL + "/ticket/auth?" + urlencode({
            "token": ticket, "service": service_url}), auth=False)
        if response.status_code >= 400:
            raise RuntimeError(f"ticket/auth: HTTP {response.status_code}")
        self._authenticated = not self._is_login_page(response, response.text)
        if not self._authenticated:
            raise RuntimeError("Портал требует интерактивного входа.")

    def _ensure_auth(self) -> None:
        if self._authenticated:
            return
        self._require_credentials()
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", self.project_nick):
            raise ValueError("Неверный код продукта")
        target = self.BASE_URL + "/project/" + self.project_nick
        probe = self._request(target)
        if probe.status_code == 200 and not self._is_login_page(probe, probe.text):
            self._authenticated = True
        elif probe.status_code == 401 or self._is_login_page(probe, probe.text):
            self._activate_ticket(target)
        else:
            raise RuntimeError(f"Каталог 1С: HTTP {probe.status_code}")

    def get(self, url: str, *, stream: bool = False):
        absolute = self._absolute(url)
        self._check_origin(absolute)
        self._ensure_auth()
        response = self._request(absolute, stream=stream)
        if response.status_code == 401 or self._is_login_page(response, "" if stream else response.text):
            response.close()
            self._authenticated = False
            self._activate_ticket(self.BASE_URL + "/project/" + self.project_nick)
            response = self._request(absolute, stream=stream)
        if response.status_code >= 400 or self._is_login_page(response, "" if stream else response.text):
            response.close()
            raise RuntimeError(f"releases.1c.ru: HTTP {response.status_code}, проверьте доступ")
        return response

    @staticmethod
    def _links(page_url: str, body: str) -> list[tuple[str, str]]:
        result = []
        pattern = r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>'
        for match in re.finditer(pattern, body or "", re.I | re.S):
            href = html.unescape(match.group(1) or "")
            title = re.sub(r"<[^>]+>", " ", match.group(2) or "")
            title = html.unescape(re.sub(r"\s+", " ", title)).strip()
            result.append((urljoin(page_url, href), title or href))
        return result

    def platform_versions(self) -> list[str]:
        self._ensure_auth()
        response = self.get("/project/" + self.project_nick)
        self._version_links = {}
        for href, _ in self._links(response.url, response.text):
            version = self._version_link(href, "version_files")
            if version and re.fullmatch(r"8\.(?:3|5)\.\d+\.\d+", version):
                self._version_links.setdefault(version, href)
        return sorted(self._version_links, key=self._version_key, reverse=True)

    def _version_link(self, href, page):
        parsed = urlparse(href)
        query = parse_qs(parsed.query)
        if (parsed.scheme == "https" and parsed.netloc == "releases.1c.ru"
                and parsed.path == "/" + page and query.get("nick") == [self.project_nick]
                and len(query.get("ver", [])) == 1):
            return query["ver"][0]
        return ""

    def version_files_url(self, version: str) -> str:
        version = str(version or "").strip()
        if version not in self._version_links:
            return self.BASE_URL + "/version_files?" + urlencode({"nick": self.project_nick, "ver": version})
        return self._version_links[version]

    def version_files(self, version: str) -> list[dict]:
        version = str(version or "").strip()
        response = self.get(self.version_files_url(version))
        result = []
        seen = set()

        for href, title in self._links(response.url, response.text or ""):
            if self._version_link(href, "version_file") != version:
                continue
            if href in seen:
                continue
            seen.add(href)
            query = parse_qs(urlparse(href).query)
            raw_path = (query.get("path") or [""])[0].replace("\\", "/")
            filename = Path(raw_path).name if raw_path else ""
            result.append({
                "version": version,
                "title": title or filename or href,
                "url": href,
                "versionFileUrl": href,
                "fileName": filename,
                "source": "releases.1c.ru",
            })
        return result

    def platform_files(self, version: str) -> list[dict]:
        return self.version_files(version)

    @staticmethod
    def _version_key(value: str) -> tuple[int, ...]:
        try:
            return tuple(int(part) for part in re.findall(r"\d+", str(value)))
        except Exception:
            return (0,)
