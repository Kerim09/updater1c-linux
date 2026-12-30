#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import hashlib
import fcntl
import secrets
import tempfile
from contextlib import contextmanager
import os
import re
from pathlib import Path
import subprocess
from typing import Any

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib
from u1c_secret_service import clear_service as secret_clear, erase_accounts
from u1c_secret_service import clear_keyring as _python_keyring_clear
from u1c_secret_service import lookup as secret_lookup
from u1c_secret_service import persistent_collection as _shared_persistent_collection
from u1c_secret_service import status as secret_service_status
from u1c_secret_service import store as secret_store

PATCH_ID = "UPDATER1C_CREDENTIAL_PERSISTENT_20260724_V4"
SERVICE = "updater1c-linux"
ITS_ACCOUNT = "its_password"


def _log(window: Any, message: str) -> None:
    try:
        window._append_log(str(message))
    except Exception:
        print(str(message))


def _base_cache(window: Any) -> dict[str, str]:
    cache = getattr(window, "_base_password_runtime_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        window._base_password_runtime_cache = cache
    return cache


# UPDATER1C_PERSISTENT_SECRET_HELPERS_20260724_V4
def _collection_label(collection):
    try:
        return str(collection.get_label() or "")
    except Exception:
        return ""


def _collection_path(collection):
    try:
        return str(collection.collection_path or "")
    except Exception:
        return ""


def _is_session_collection(collection):
    label = _collection_label(collection).strip().casefold()
    path_value = _collection_path(collection).strip().casefold()

    return (
        label in ("session", "сеанс")
        or path_value.endswith("/session")
        or "/session/" in path_value
    )


def _persistent_collection():
    return _shared_persistent_collection()


def _persistent_collection_status():
    return secret_service_status()


def _normalize_base_for_secret(base):
    kind = str(
        base.get("kind")
        or base.get("type")
        or "file"
    ).strip().casefold()

    connect = str(
        base.get("connect")
        or base.get("path")
        or base.get("server_path")
        or ""
    ).strip()

    match = re.search(
        r'(?i)(?:^|;)\s*File\s*=\s*"((?:[^"]|"")*)"',
        connect,
    )

    if match:
        kind = "file"
        connect = match.group(1).replace('""', '"').strip()

    if kind in ("file", "файловая", "filesystem"):
        kind = "file"
        try:
            connect = str(
                Path(connect).expanduser().resolve(strict=False)
            )
        except Exception:
            connect = os.path.normpath(connect)
    elif kind in ("server", "серверная"):
        kind = "server"
        connect = connect.replace("/", "\\").strip("\\").casefold()
    elif kind in ("web", "http", "https"):
        kind = "web"
        connect = connect.rstrip("/").casefold()

    return kind, connect


def _stable_base_secret_id(base):
    kind, connect = _normalize_base_for_secret(base)
    identity = base.get("_local_id") or base.get("_v8i_id")
    if identity:
        kind, connect = "profile", identity
    digest = hashlib.sha256(
        f"{kind}\0{connect}".encode("utf-8", errors="replace")
    ).hexdigest()
    return f"base:{digest}"


def _stable_its_secret_id(window):
    digest = hashlib.sha256(
        b"updater1c-linux:its-password-v1"
    ).hexdigest()

    return f"its:{digest}"



def _secret_tool_lookup(account: str) -> str:
    return secret_lookup(account)




def _secret_tool_store(
    account: str,
    password: str,
    label: str,
) -> bool:
    if not account or not password:
        return False

    return secret_store(account, password, label)




def _secret_tool_clear(account: str) -> bool:
    if not account:
        return False

    return secret_clear(account)



def _python_keyring_lookup(account: str) -> str:
    for service in (SERVICE, "Обновлятор 1С", "updater1c"):
        try:
            import keyring
            value = keyring.get_password(service, account) or ""
            if value:
                return value
        except Exception:
            pass
    return ""


def _python_keyring_store(account: str, password: str) -> bool:
    try:
        import keyring
        keyring.set_password(SERVICE, account, password)
        return (keyring.get_password(SERVICE, account) or "") == password
    except Exception:
        return False


def _legacy_its_lookup() -> str:
    try:
        from secret_store import get_secret, its_password_account
        return get_secret(its_password_account()) or ""
    except Exception:
        return ""


def _legacy_its_store(password: str) -> bool:
    try:
        from secret_store import set_secret, its_password_account
        set_secret(its_password_account(), password)
        return True
    except Exception:
        return False



def _candidate_ids(window: Any, base: dict) -> list[str]:
    result = []

    stable = _stable_base_secret_id(base)
    if stable:
        result.append(stable)

    configured = str(
        base.get("password_secret_id")
        or ""
    ).strip()

    if configured and configured not in result and configured.startswith("base:"):
        others = [b for b in getattr(window, "bases", []) if b.get("password_secret_id") == configured
                  and b.get("_local_id") != base.get("_local_id")]
        if not others:
            result.append(configured)
    if base.get("_local_id") or base.get("_v8i_id"):
        return result

    try:
        generated = str(
            window.base_secret_id(base)
            or ""
        ).strip()

        if generated and generated not in result:
            result.append(generated)
    except Exception:
        pass

    return result




def _lookup_base(
    window: Any,
    base: dict,
) -> tuple[str, str]:
    cache = _base_cache(window)
    stable = _stable_base_secret_id(base)

    for secret_id in _candidate_ids(window, base):
        if cache.get(secret_id):
            value = str(cache[secret_id])
        else:
            value = _secret_tool_lookup(secret_id)

        if not value:
            continue

        # Reuse an unambiguous legacy reference. Reading a password must
        # never create a second persistent copy or change the identifier.
        cache[secret_id] = value
        return secret_id, value

    return stable, ""




def _store_base(
    window: Any,
    base: dict,
    password: str,
) -> tuple[str, bool]:
    candidates = _candidate_ids(window, base)
    configured = base.get("password_secret_id")
    secret_id = configured if configured in candidates else _stable_base_secret_id(base)

    if not secret_id:
        return "", False

    _base_cache(window)[secret_id] = password

    stored = _secret_tool_store(
        secret_id,
        password,
        f"Обновлятор 1С — {base.get('name') or 'база 1С'}",
    )

    if stored:
        base["password_secret_id"] = secret_id
        base["password_saved"] = True

    return secret_id, stored




def _legacy_slots():
    return (_stable_its_secret_id(None), ITS_ACCOUNT, "updater1c-linux:its-password")


def _owner(settings):
    return str(settings.get("its_legacy_login", settings.get("its_secret_login",
               settings.get("its_login") if settings.get("its_password_saved") else "")) or "").strip()


def _index(login):
    # Файл содержит только номер поколения или запрет чтения. Запись отдельно
    # от модели нужна, чтобы старая копия настроек не вернула удалённый пароль.
    key = hashlib.sha256(login.encode("utf-8")).hexdigest()
    return Path.home() / ".config" / "updater1c-linux" / ("its-" + key + ".ref")


def _generation(path):
    try:
        value = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeError):
        return "disabled"
    return value if re.fullmatch("[0-9a-f]{32}", value) else "disabled"


def _set_generation(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="ascii") as stream:
        tmp = Path(stream.name)
        try:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


@contextmanager
def _changing(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
        os.fsync(fd)
    finally:
        os.close(fd)


def _slot(path, generation):
    return path.stem + ":" + generation


def read_its_secret(settings=None) -> str:
    """Выбираем один пароль локально, без перебора на сервере."""
    slots = _legacy_slots()
    if settings is not None:
        login = str(settings.get("its_login") or "").strip()
        if not login:
            return ""
        path = _index(login)
        generation = _generation(path)
        if generation == "disabled":
            return ""
        if generation:
            slots = (_slot(path, generation),)
        elif _owner(settings) != login:
            return ""
    for account in slots:
        value = _secret_tool_lookup(account)
        if value and "\ufffd" not in value:
            # За время диалога разблокировки запись могла быть удалена.
            if settings is not None and _generation(path) != generation:
                return ""
            return value
    return ""


def _lookup_its(window: Any) -> str:
    settings = window.settings
    login = str(settings.get("its_login") or "").strip()
    if not login or (settings.get("its_secret_login", login) != login
                     and not _generation(_index(login))):
        return ""
    return read_its_secret(dict(settings))


def _update_its(settings, password):
    """Новая запись не заменяет чужой секрет и не зависит от старых слотов."""
    login = str(settings.get("its_login") or "").strip()
    if not login or "\ufffd" in password:
        return False
    path = _index(login)
    try:
        with _changing(path):
            old = _generation(path)
            previous = [_slot(path, old)] if old and old != "disabled" else []
            if old == "disabled":
                pending = path.read_text(encoding="ascii")
                if re.fullmatch("disabled:[0-9a-f]{32}", pending):
                    previous.append(_slot(path, pending.split(":")[1]))
            if not password:
                # Блокируем чтение даже при недоступном кошельке. Не подтверждаем
                # удаление в самом кошельке, пока провайдер не ответил.
                if _owner(settings) == login:
                    previous.extend(_legacy_slots())
                if old != "disabled" and old:
                    _set_generation(path, "disabled:" + old)
                elif not old:
                    _set_generation(path, "disabled")
                done = erase_accounts(previous)
                if done:
                    _set_generation(path, "disabled")
                return done
            generation = secrets.token_hex(16)
            slot = _slot(path, generation)
            if not _secret_tool_store(slot, password, "Обновлятор 1С — пароль ИТС"):
                return False
            try:
                _set_generation(path, generation)
            except OSError:
                erase_accounts([slot])
                raise
            if previous:
                erase_accounts(previous)
            return True
    except (OSError, UnicodeError):
        return False


def _store_its(window: Any, password: str) -> bool:
    window._its_password_runtime_cache = ""
    if not password or not _update_its(window.settings, password):
        return False
    window.settings.setdefault("its_legacy_login", _owner(window.settings))
    window.settings["its_password_saved"] = True
    window.settings["its_secret_login"] = window.settings["its_login"]
    return True


def install(main_window_class: Any) -> None:
    if getattr(main_window_class, "_u1c_credentials_patch_id", "") == PATCH_ID:
        return

    original_init = main_window_class.__init__

    def keyring_get_password(self, secret_id):
        secret_id = str(secret_id or "").strip()
        if not secret_id:
            return ""
        cache = _base_cache(self)
        if cache.get(secret_id):
            return str(cache[secret_id])
        value = _secret_tool_lookup(secret_id)
        if value:
            cache[secret_id] = value
        return value

    def keyring_set_password(self, secret_id, password):
        secret_id = str(secret_id or "").strip()
        password = str(password or "")
        if not secret_id:
            return False
        cache = _base_cache(self)
        if not password:
            cache.pop(secret_id, None)
            results = [_secret_tool_clear(secret_id), _python_keyring_clear(secret_id)]
            return any(results)
        cache[secret_id] = password
        return _secret_tool_store(secret_id, password, "Обновлятор 1С — пароль базы")

    def get_base_password(self, base):
        base = base if isinstance(base, dict) else {}
        secret_id, value = _lookup_base(self, base)
        if value:
            base["password_secret_id"] = secret_id
            base["password_saved"] = True
            return value

        old_plain = str(
            base.get("password")
            or base.get("pwd")
            or base.get("pass")
            or ""
        )
        if old_plain:
            secret_id, stored = _store_base(self, base, old_plain)
            if secret_id:
                base["password_secret_id"] = secret_id
                base["password_saved"] = bool(stored)
            for key in ("password", "pwd", "pass"):
                base.pop(key, None)
            try:
                self.save_config_safe()
            except Exception:
                pass
            return old_plain
        return ""

    def clear_base_password(self, base):
        # UPDATER1C_FIX_1_2_23_PASSWORD_CLEAR_ACTIVE
        if not isinstance(base, dict):
            return False
        cache = _base_cache(self)
        deleted = set()
        for secret_id in set(_candidate_ids(self, base)):
            cache.pop(secret_id, None)
            if self.keyring_set_password(secret_id, ""):
                deleted.add(secret_id)
        if base.get("password_saved") and (not deleted or (
                base.get("password_secret_id") and base["password_secret_id"] not in deleted)):
            _log(self, "Хранилище не подтвердило удаление. Ссылка на запись сохранена.")
            return False
        for field in ("password", "pass", "pwd"):
            base.pop(field, None)
        base["password_saved"] = False
        base["password_secret_id"] = ""
        return True

    def set_base_password(self, base, password):
        base = base if isinstance(base, dict) else {}
        password = str(password or "")

        if password == "":
            return self.clear_base_password(base)

        secret_id, stored = _store_base(self, base, password)
        if stored:
            base["password_secret_id"] = secret_id
            base["password_saved"] = True

        for key in ("password", "pwd", "pass"):
            base.pop(key, None)

        if not stored:
            _log(
                self,
                "ВНИМАНИЕ: пароль базы сохранён только в памяти "
                "текущей сессии приложения.",
            )
        return stored

    def save_current_credentials_to_selected_base(self, silent=False):
        vals = self.selected_base_values()
        if not vals or vals.get("is_group"):
            return False

        idx = self.selected_base_index()
        if idx < 0 or idx >= len(self.bases):
            return False

        base = self.bases[idx]
        if not isinstance(base, dict):
            return False

        user = self.get_base_user_text()
        typed_password = self.get_base_password_text()

        base["user"] = user
        base["login"] = user
        base["username"] = user

        saved = True
        if getattr(self, "_password_edited", False) or not silent:
            if typed_password:
                saved = self.set_base_password(base, typed_password)
            else:
                saved = self.clear_base_password(base)
            self._password_edited = False
        if not self.save_config_safe() or not saved:
            return False

        if not silent:
            _log(
                self,
                f"Учётные данные сохранены: {base.get('name') or '-'}; "
                f"пароль в хранилище: "
                f"{'да' if base.get('password_saved') else 'нет'}.",
            )
        return True

    def get_launch_credentials_for_selected_base(self, base):
        base = base if isinstance(base, dict) else {}

        form_user = self.get_base_user_text()
        form_password = self.get_base_password_text()

        user = form_user or str(
            base.get("user")
            or base.get("username")
            or base.get("login")
            or ""
        ).strip()

        password = form_password or self.get_base_password(base)

        if form_password:
            ids = _candidate_ids(self, base)
            if ids:
                _base_cache(self)[ids[0]] = form_password

        return user, password

    def on_base_selection_changed(self, *_):
        if getattr(self, "_loading_base_credentials", False):
            return

        vals = self.selected_base_values()
        self._loading_base_credentials = True
        try:
            if not vals or vals.get("is_group"):
                self.base_user.set_text("")
                self.base_password.set_text("")
                return

            base = self.selected_base_config(vals)
            user = str(
                base.get("user")
                or base.get("username")
                or base.get("login")
                or ""
            )
            password = self.get_base_password(base)

            self.base_user.set_text(user)
            self.base_password.set_text(password)
        finally:
            self._loading_base_credentials = False
            self._password_edited = False
            try:
                self.update_base_action_sensitivity()
            except Exception:
                pass

    def current_base_dict(self):
        vals = self.selected_base_values()
        if not vals or vals.get("is_group"):
            return None

        base = self.selected_base_config(vals)
        result = dict(base if isinstance(base, dict) else {})
        result.setdefault("name", vals.get("name") or "")
        result.setdefault("kind", vals.get("kind") or "file")
        result.setdefault("connect", vals.get("connect") or "")
        result.setdefault("platform_version", vals.get("platform") or "8.*")
        result.setdefault("db_type", vals.get("db") or "")

        user, password = self.get_launch_credentials_for_selected_base(base)
        result["user"] = user
        result["login"] = user
        result["username"] = user
        result["password"] = password
        return result

    def get_its_password_for_update(self, *, cached_only=False):
        # Никогда не используем кэш старой модели или несохранённый новый логин.
        login = str(self.settings.get("its_login") or "").strip()
        if not login or getattr(self, "_its_busy", False):
            return ""
        if hasattr(self, "its_login_entry") and self.its_login_entry.get_text().strip() != login:
            return ""
        if hasattr(self, "its_password_entry"):
            typed = self.its_password_entry.get_text()
            if typed:
                return typed
        return "" if cached_only else _lookup_its(self)

    def save_its_settings_to_store(self, *, cleared=False):
        login = (self.its_login_entry.get_text() if hasattr(self, "its_login_entry")
                 else str(self.settings.get("its_login") or "")).strip()
        previous = str(self.settings.get("its_login") or "").strip()
        self.settings.setdefault("its_legacy_login", _owner(self.settings))
        self._its_password_runtime_cache = ""
        self.settings["its_login"] = login
        self.settings.pop("its_password", None)
        if login != previous and self.settings.get("its_secret_login") != login:
            self.settings["its_password_saved"] = False
            self.settings.setdefault("its_secret_login", previous)
        if cleared:
            self.settings["its_password_saved"] = False
        self.config["settings"] = self.settings
        return self.save_config_safe()

    def patched_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        _base_cache(self)
        self._its_password_runtime_cache = ""

        # Закрытая при запуске ключница не означает удаления записи.
        self._password_edited = False

    main_window_class.__init__ = patched_init
    main_window_class.keyring_get_password = keyring_get_password
    main_window_class.keyring_set_password = keyring_set_password
    main_window_class.get_base_password = get_base_password
    main_window_class.set_base_password = set_base_password
    main_window_class.clear_base_password = clear_base_password
    main_window_class.save_current_credentials_to_selected_base = (
        save_current_credentials_to_selected_base
    )
    main_window_class.get_launch_credentials_for_selected_base = (
        get_launch_credentials_for_selected_base
    )
    main_window_class.on_base_selection_changed = on_base_selection_changed
    main_window_class.current_base_dict = current_base_dict
    main_window_class.get_its_password_for_update = get_its_password_for_update
    main_window_class.save_its_settings_to_store = save_its_settings_to_store
    main_window_class._u1c_credentials_patch_id = PATCH_ID

    print(f"{PATCH_ID}: установлен")
