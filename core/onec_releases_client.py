"""Минимальный GTK-совместимый клиент каталога releases.1c.ru.

Модуль намеренно не импортирует Qt и не зависит от ``main.py``. Он отвечает
за авторизацию, получение версий и списка файлов релиза.
Скачивание выполняется отдельным кодом GTK, который умеет проверять HTML,
Content-Disposition, размер и временный ``.part``-файл.
"""

from __future__ import annotations

import base64
import html
from html.parser import HTMLParser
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


class _LoginForm(HTMLParser):
    """Принимаем только штатную форму входа, адрес отправки задан клиентом."""

    def __init__(self):
        super().__init__()
        self.forms = []
        self.fields = None
        self.cancel = False

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "form":
            self.fields = None
            if (data.get("method", "").lower() == "post" and
                    data.get("action") in ("/login", "https://login.1c.ru/login")):
                self.fields = {}
                self.forms.append(self.fields)
        elif tag == "input" and self.fields is not None:
            name = data.get("name")
            if name in self.fields or name not in (
                "username", "password", "execution", "_eventId", "inviteCode",
                "inviteType", "geolocation", "submit", "rememberMe", "anotherComputer"
            ):
                self.cancel = True
            if name in ("execution", "_eventId") and data.get("type") != "hidden":
                self.cancel = True
            if name == "password" and data.get("type") != "password":
                self.cancel = True
            self.fields[name] = data.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.fields = None

    @classmethod
    def read(cls, response, origin):
        parsed = urlparse(response.url)
        if (parsed.scheme != "https" or parsed.netloc != "login.1c.ru"
                or parsed.path != "/login" or parsed.params or parsed.fragment
                or parse_qs(parsed.query, keep_blank_values=True) != {
                    "service": [f"https://{origin}/public/security_check"]}
                or re.search(r"captcha|одноразов|двухфактор|one.time.password", response.text, re.I)):
            return None
        parser = cls()
        parser.feed(response.text)
        if parser.cancel or len(parser.forms) != 1:
            return None
        fields = parser.forms[0]
        if (not fields.get("execution") or fields.get("_eventId") != "submit"
                or "username" not in fields or "password" not in fields):
            return None
        return {k: fields[k] for k in ("execution", "_eventId")}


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
            or urlparse(final_url).hostname == "login.1c.ru"
            or "login.1c.ru/login" in low
            or ("логин" in low and "пароль" in low and "releases.1c.ru" not in low)
        )

    def _auth(self):
        # Для пары строк requests выбрал бы Latin-1.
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
        if not isinstance(ticket, str) or not ticket:
            raise RuntimeError("Сервис не выдал билет доступа к каталогу.")
        return str(ticket)

    def _request(self, url, *, stream=False):
        for _ in range(10):
            self._check_origin(url, ("releases.1c.ru", "login.1c.ru"))
            try:
                response = self.session.get(
                    url, timeout=90,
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
        raise RuntimeError("Слишком много перенаправлений в каталоге")

    @staticmethod
    def _check_status(response):
        status = response.status_code
        if status == 200:
            return
        response.close()
        reason = {401: "требуется вход", 403: "доступ отклонён, проверьте права на продукт",
                  404: "релиз не найден", 429: "ограничение частоты запросов"}.get(
                      status, "сервис недоступен" if status >= 500 else "неожиданный ответ")
        raise RuntimeError(f"Каталог 1С: HTTP {status}, {reason}")

    def login_redirect(self, page, origin):
        if not re.fullmatch(r"(?:releases|dl[0-9]+)\.1c\.ru", origin):
            raise ValueError("Неизвестный узел 1С")
        # Сам каталог выбирает службу входа. Логин и пароль отправляем один раз,
        # только в проверенную форму login.1c.ru, без автоматического повтора POST.
        fields = _LoginForm.read(page, origin)
        page.close()
        if not fields:
            raise RuntimeError("Портал 1С требует интерактивного входа.")
        fields.update(username=self.login, password=self.password)
        try:
            result = self.session.post(self.LOGIN_URL + "/login", data=fields,
                                       timeout=45, allow_redirects=False)
        except Exception as exc:
            raise RuntimeError(f"Вход 1С: {type(exc).__name__}") from None
        location = result.headers.get("Location", "")
        status = result.status_code
        result.close()
        if status not in (302, 303) or not location:
            raise RuntimeError(f"Вход 1С не подтверждён (HTTP {status}). Проверьте вход на портале.")
        service = urljoin(self.LOGIN_URL, location)
        self._check_origin(service, (origin,))
        if urlparse(service).path != "/public/security_check":
            raise RuntimeError("Портал 1С требует интерактивного входа.")
        return service

    def _sign_in(self, page):
        response = self._request(self.login_redirect(page, "releases.1c.ru"))
        self._check_status(response)
        if self._is_login_page(response, response.text):
            response.close()
            raise RuntimeError("Сеанс каталога 1С не подтверждён.")
        self._check_origin(response.url)
        response.close()

    def _ensure_auth(self):
        if self._authenticated:
            return
        self._require_credentials()
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", self.project_nick):
            raise ValueError("Неверный код продукта")
        probe = self._request(self.BASE_URL + "/project/" + self.project_nick)
        self._check_status(probe)
        if self._is_login_page(probe, probe.text):
            self._sign_in(probe)
        else:
            self._check_origin(probe.url)
            probe.close()
        self._authenticated = True

    def get(self, url: str, *, stream: bool = False):
        absolute = self._absolute(url)
        self._check_origin(absolute)
        renew = self._authenticated
        self._ensure_auth()
        for attempt in range(2):
            response = self._request(absolute, stream=stream)
            if response.status_code != 401 and not self._is_login_page(
                    response, "" if stream else response.text):
                self._check_status(response)
                self._check_origin(response.url)
                return response
            response.close()
            self._authenticated = False
            if not renew or attempt:
                raise RuntimeError("Сеанс 1С истёк. Требуется повторный вход.")
            self._ensure_auth()

    @staticmethod
    def file_checksum(body):
        text = html.unescape(re.sub(r"<[^>]*>", " ", body))
        match = re.search(r"контрольная\s+сумма\s+SHA-?(512|256)\s*:\s*([0-9a-f]+)\b", text, re.I)
        if match and len(match[2]) == int(match[1]) // 4:
            return match[2].lower()
        if re.search(r"контрольная\s+сумма", text, re.I):
            raise RuntimeError("Не удалось определить официальную контрольную сумму")
        return ""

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
