#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import copy
import tempfile
import uuid
import hashlib
import os
import re
import shutil
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk


PATCH_ID = "UPDATER1C_IBASES_BIDIRECTIONAL_20260710_V2"


def _log(window, message: str) -> None:
    try:
        window._append_log(str(message))
    except Exception:
        print(str(message))


def _show_error(window, title: str, message: str) -> None:
    try:
        dialog = Gtk.MessageDialog(
            transient_for=window,
            flags=0,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dialog.format_secondary_text(str(message))
        dialog.run()
        dialog.destroy()
    except Exception:
        _log(window, f"{title}: {message}")


def _show_info(window, title: str, message: str) -> None:
    try:
        dialog = Gtk.MessageDialog(
            transient_for=window,
            flags=0,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dialog.format_secondary_text(str(message))
        dialog.run()
        dialog.destroy()
    except Exception:
        _log(window, f"{title}: {message}")


def _confirm_delete(window, name: str, connect: str) -> bool:
    dialog = Gtk.MessageDialog(
        transient_for=window,
        flags=0,
        message_type=Gtk.MessageType.QUESTION,
        buttons=Gtk.ButtonsType.YES_NO,
        text="Удалить базу из списков?",
    )
    dialog.format_secondary_text(
        f"База: {name or '-'}\n"
        f"Подключение: {connect or '-'}\n\n"
        "Запись будет удалена из Обновлятора и из списка запуска 1С.\n"
        "Файлы базы и сама база данных удаляться не будут."
    )
    try:
        dialog.set_default_response(Gtk.ResponseType.NO)
    except Exception:
        pass
    response = dialog.run()
    dialog.destroy()
    return response == Gtk.ResponseType.YES


def _is_group(base) -> bool:
    if not isinstance(base, dict):
        return True
    kind = str(base.get("kind") or base.get("type") or "").strip().lower()
    return bool(base.get("is_group")) or kind == "group"


def _v8i_quoted_value(value: str) -> str:
    value = str(value or "").strip()
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    return value.replace('""', '"')


def _folder_for_v8i(value: str) -> str:
    """Нормализует группу во внешний формат ibases.v8i."""
    value = _v8i_quoted_value(str(value or "").strip())

    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        value = value[1:-1].strip()

    value = value.strip()

    if not value or value == "/":
        return "/"

    # Во внутреннем представлении ведущий / нам не важен.
    value = value.lstrip("/")

    return "/" + value


def _extract_connect_value(connect: str, key: str) -> str:
    connect = str(connect or "")
    match = re.search(
        rf'(?i)(?:^|;)\s*{re.escape(key)}\s*=\s*"((?:[^"]|"")*)"',
        connect,
    )
    if match:
        return match.group(1).replace('""', '"').strip()

    match = re.search(
        rf"(?i)(?:^|;)\s*{re.escape(key)}\s*=\s*([^;]*)",
        connect,
    )
    if match:
        return _v8i_quoted_value(match.group(1))
    return ""


def _kind_connect(base: dict) -> tuple[str, str]:
    kind = str(base.get("kind") or base.get("type") or "file").strip().lower()
    connect = str(base.get("connect") or "").strip()
    low = connect.lower()

    if low.startswith("file="):
        return "file", _extract_connect_value(connect, "File")

    if "srvr=" in low and "ref=" in low:
        server = _extract_connect_value(connect, "Srvr")
        database = _extract_connect_value(connect, "Ref")
        return "server", f"{server}\\{database}" if server and database else connect

    if low.startswith(("ws=", "wsurl=", "web=")):
        for key in ("WS", "WsUrl", "Web"):
            value = _extract_connect_value(connect, key)
            if value:
                return "web", value

    if low.startswith(("http://", "https://")):
        return "web", connect

    if kind in ("filesystem", "файловая"):
        kind = "file"

    return kind or "file", connect


def _sync_key(base: dict):
    if not isinstance(base, dict) or _is_group(base):
        return None
    uid = base.get("_v8i_id") or base.get("ID")
    if uid:
        return "id", str(uid).casefold()
    kind, connect = _kind_connect(base)
    if kind == "file":
        connect = os.path.normpath(os.path.expanduser(connect))
    return (kind, connect, base.get("user") or base.get("login") or "",
            base.get("name", ""), base.get("client_mode", "auto"))


def _read_document(path: Path) -> dict:
    path = Path(path)
    if path.is_symlink():
        raise ValueError("Ссылка вместо списка 1С")
    raw = path.read_bytes() if path.exists() else None
    if raw is not None and not raw:
        raise ValueError("Пустой файл списка 1С. Проверьте незавершённую запись.")
    body = raw or b""
    bom, encoding = b"", "utf-8"
    for marker, codec in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"),
                          (b"\xfe\xff", "utf-16-be")):
        if body.startswith(marker):
            bom, encoding = marker, codec
            break
    text = body[len(bom):].decode(encoding)
    if "\x00" in text or "\ufffd" in text:
        raise ValueError("Нераспознанная кодировка списка 1С")
    doc = {"encoding": encoding, "bom": bom if raw is not None else b"\xef\xbb\xbf",
           "newline": "\r\n" if not text or "\r\n" in text else "\n",
           "raw": raw, "preamble": [], "sections": []}
    current = None
    for line in text.splitlines(keepends=True):
        content = line.rstrip("\r\n")
        ending = line[len(content):]
        key = content.strip()
        if key.startswith("["):
            if not key.endswith("]") or not key[1:-1].strip():
                raise ValueError("Повреждён заголовок списка 1С")
            current = {"name": key[1:-1].strip(), "lines": [], "endings": []}
            doc["sections"].append(current)
        elif key and not key.startswith((";", "#")) and ("=" not in key or current is None):
            raise ValueError("Повреждена строка списка 1С")
        if current is None:
            doc["preamble"].append(line)
        else:
            current["lines"].append(content)
            current["endings"].append(ending)
    ids = set()
    for section in doc["sections"]:
        values = _section_values(section)
        uid = values.get("id", "").casefold()
        if uid and uid in ids:
            raise ValueError("Повторяющийся ID в списке 1С")
        ids.add(uid)
        if not values.get("connect") and "folder" not in values:
            raise ValueError("Не хватает параметров секции 1С")
    return doc


def _section_values(section):
    result = {}
    for line in section["lines"]:
        if line.lstrip().startswith(("[", ";", "#")) or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().casefold()
        if key in result and key in ("connect", "folder", "id", "version", "app"):
            raise ValueError("Повтор ключевого поля 1С")
        result[key] = value.strip() if key == "connect" else _v8i_quoted_value(value)
    return result


def _section_item(section, path):
    fields = _section_values(section)
    raw = fields.get("connect")
    if not raw:
        return None
    kind, connect = _kind_connect({"connect": raw})
    if not connect or (kind == "file" and not re.match("(?i)^file\\s*=", raw)):
        raise ValueError("Неизвестный формат подключения 1С")
    login = _extract_connect_value(raw, "Usr")
    item = {"name": section["name"], "kind": kind, "type": kind, "connect": connect,
            "user": login, "username": login, "login": login,
            "group": fields.get("folder", "").replace("\\", "/").strip("/") or "Без группы",
            "platform_version": fields.get("version", ""), "source": "ibases.v8i",
            "client_mode": {"thinclient": "thin", "thickclient": "thick"}.get(
                fields.get("app", "").casefold(), "auto"),
            "_v8i_id": fields.get("id", ""), "_source_v8i": str(path),
            "_v8i_external": fields.get("external", "0") != "0"}
    _aliases(item)
    return item


def _aliases(item):
    item["type"] = item["kind"]
    item["login"] = item["username"] = item.get("user", "")
    if item["kind"] == "server":
        item["server_name"], _, item["db_name"] = item["connect"].partition("\\")
    else:
        item.pop("server_name", None)
        item.pop("db_name", None)


def _render_document(document):
    nl = document["newline"]
    chunks = list(document["preamble"])
    for section in document["sections"]:
        endings = section.get("endings", [])
        for i, line in enumerate(section["lines"]):
            if chunks and not chunks[-1].endswith(("\r", "\n")):
                chunks.append(nl)
            chunks.append(line + (endings[i] if i < len(endings) else nl))
    return "".join(chunks)


def _bytes(document):
    return document["bom"] + _render_document(document).encode(document["encoding"])


def _write_document(path: Path, document: dict) -> bool:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    old = document["raw"]
    new = _bytes(document)
    if old == new:
        return False
    if path.is_symlink():
        raise ValueError("Отказ записи по ссылке")
    original = path.stat() if old is not None else None
    if original and (original.st_uid != os.geteuid() or not os.access(path, os.W_OK)
                     or original.st_nlink != 1):
        raise PermissionError("Список недоступен для записи или является общим")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".v8i-", delete=False) as out:
            tmp = Path(out.name)
            out.write(new)
            out.flush()
            if original:
                os.fchmod(out.fileno(), original.st_mode & 0o777)
            os.fsync(out.fileno())
        if _bytes(_read_document(tmp)) != new:
            raise OSError("Не удалось проверить новый список")
        if path.is_symlink() or (path.read_bytes() if path.exists() else None) != old:
            raise RuntimeError("Список 1С изменён другим приложением")
        os.replace(tmp, path)
        tmp = None
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        if path.read_bytes() != new:
            raise OSError("Контрольное чтение списка 1С не совпало")
        document["raw"] = new
        return True
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _escape(value) -> str:
    return (
        str(value or "")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace('"', '""')
        .strip()
    )


def _connect_string(base: dict) -> str:
    kind, connect = _kind_connect(base)
    kind = str(kind or "file").strip().lower()
    connect = str(connect or "").strip()
    user = str(
        base.get("user")
        or base.get("login")
        or base.get("username")
        or ""
    ).strip()

    if kind == "server":
        if "\\" in connect:
            server, database = connect.split("\\", 1)
        elif "/" in connect and not connect.lower().startswith(("http://", "https://")):
            server, database = connect.split("/", 1)
        else:
            server = str(base.get("server_name") or connect).strip()
            database = str(base.get("db_name") or "").strip()

        if not server or not database:
            raise RuntimeError(
                "Для серверной базы должны быть заполнены сервер и имя информационной базы."
            )
        result = f'Srvr="{_escape(server)}";Ref="{_escape(database)}";'

    elif kind == "web":
        if not connect:
            raise RuntimeError("Для web-базы не заполнен URL.")
        result = f'ws="{_escape(connect)}";'

    else:
        if not connect:
            raise RuntimeError("Для файловой базы не заполнен путь.")
        result = f'File="{_escape(str(Path(connect).expanduser()))}";'

    if user:
        result += f'Usr="{_escape(user)}";'

    return result


def _candidate_paths(window) -> list[Path]:
    result = []
    seen = set()

    try:
        for path in window.ibases_v8i_candidate_paths() or []:
            path = Path(path).expanduser()
            key = str(path)
            if key not in seen:
                seen.add(key)
                result.append(path)
    except Exception:
        pass

    home = Path.home()
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))

    for path in (
        home / ".1C" / "1cestart" / "ibases.v8i",
        home / ".1C" / "1CEStart" / "ibases.v8i",
        home / ".1cv8" / "1C" / "1CEStart" / "ibases.v8i",
        xdg / "1C" / "1CEStart" / "ibases.v8i",
        xdg / "1C" / "1cestart" / "ibases.v8i",
    ):
        key = str(path)
        if key not in seen:
            seen.add(key)
            result.append(path)

    return result


def _primary_path(window, base=None, create=False):
    configured = window.settings.get("one_c_ibases_path")
    default = Path.home() / ".1C" / "1cestart" / "ibases.v8i"
    path = Path(configured).expanduser() if configured else default
    if not configured and not default.exists():
        path = next((p for p in _candidate_paths(window)
                     if p.name.casefold() == "ibases.v8i" and p.is_file()
                     and "backup" not in p.parent.name.casefold()), default)
    if (path.name.casefold() != "ibases.v8i" or not path.is_absolute()
            or path.resolve() != path or
            not (Path.home().resolve() in path.parents or
                 Path(tempfile.gettempdir()).resolve() in path.parents)):
        raise ValueError("Для записи необходим личный ibases.v8i")
    for cfg in {default.with_name("1cestart.cfg"), path.with_name("1cestart.cfg"),
                Path("/opt/1cv8/conf/1cestart.cfg"), Path("/etc/1C/1cestart.cfg")}:
        if not cfg.is_file():
            continue
        data = cfg.read_bytes()
        codec = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        for line in data.decode(codec).splitlines():
            key, _, value = line.partition("=")
            if key.strip().lower() != "commoninfobases":
                continue
            for source in value.split(";"):
                shared = Path(source.strip().strip('"')).expanduser()
                if not shared.is_absolute():
                    shared = cfg.parent / shared
                if shared.resolve() == path:
                    raise ValueError("Список CommonInfoBases доступен только для чтения")
    if base and (base.get("_v8i_external") or base.get("_source_v8i", str(path)) != str(path)):
        raise ValueError("Общий список доступен только для чтения")
    return path


def _snapshot(base):
    kind, connect = _kind_connect(base)
    return {"name": str(base["name"]).strip(), "kind": kind, "connect": connect,
            "group": base.get("group", "").strip("/") or "Без группы",
            "platform_version": base.get("platform_version", ""),
            "client_mode": base.get("client_mode") or "auto",
            "user": base.get("user") or base.get("login") or ""}


def _assign(base, external, path):
    base.setdefault("_local_id", external.get("_v8i_id") or str(uuid.uuid4()))
    base["_v8i_id"] = external.get("_v8i_id", "")
    base["_v8i_external"] = external.get("_v8i_external", False)
    base["_source_v8i"] = str(path)
    base["source"] = "ibases.v8i"
    base["_v8i_base"] = _snapshot(external)
    _aliases(base)


def _match(base, items):
    uid = base.get("_v8i_id")
    if uid:
        return next((pair for pair in items if pair[0]["_v8i_id"].casefold() == uid.casefold()), None)
    local = base.get("_v8i_base") or base
    options = [pair for pair in items if _kind_connect(pair[0]) == _kind_connect(local)]
    if not options:
        return None
    for key in ("name", "user", "client_mode"):
        if len(options) == 1:
            break
        if key in local:
            same = [pair for pair in options if pair[0].get(key) == local[key]]
            if same:
                options = same
    if len(options) != 1:
        raise ValueError("Неоднозначное подключение без ID. Проверьте список 1С.")
    return options[0]


def _merge(base, external, ancestor):
    local = _snapshot(base)
    remote = _snapshot(external)
    for field in remote:
        if remote[field] == ancestor.get(field):
            continue
        if local[field] != ancestor.get(field) and local[field] != remote[field]:
            raise RuntimeError("Одновременное изменение поля " + field)
        local[field] = remote[field]
    base.update(local)
    _aliases(base)


def _set_field(section, key, value):
    if "\r" in value or "\n" in value:
        raise ValueError("Недопустимый перевод строки")
    lines = section["lines"]
    for i, line in enumerate(lines):
        match = re.match(r"^(\s*" + key + r"\s*=\s*)(.*)$", line, re.I)
        if match:
            old = match[2]
            if key != "Connect" and old.startswith('"') and old.endswith('"'):
                value = '"' + _escape(value) + '"'
            lines[i] = match[1] + value
            return
    lines.append(key + "=" + value)


def _patch_section(section, base, old):
    values = _snapshot(base)
    if re.search(r"(?i)(?:^|;)\s*(?:pwd|password)\s*=", values["connect"]):
        raise ValueError("Пароль в подключении не допускается")
    if not values["name"] or any(x in values["name"] for x in "\r\n]"):
        raise ValueError("Недопустимое имя базы")
    if old.get("name") != values["name"]:
        section["name"] = values["name"]
        section["lines"][0] = "[" + section["name"] + "]"
    if any(values[k] != old.get(k) for k in ("kind", "connect", "user")):
        original = _section_values(section).get("connect", "")
        result = _connect_string(base)
        # Keep additional connection attributes, including quoted semicolons.
        if original:
            parts = re.findall(r'((?:[^";]|"(?:[^"]|"")*")+)(?:;|$)', original)
            for part in parts:
                if part.partition("=")[0].strip().lower() not in ("file", "srvr", "ref", "ws", "wsurl", "web", "usr"):
                    result += part + ";"
        _set_field(section, "Connect", result)
    if values["group"] != old.get("group"):
        group = values["group"]
        _set_field(section, "Folder", "/" if group == "Без группы" else _folder_for_v8i(group))
    if values["client_mode"] != old.get("client_mode"):
        _set_field(section, "App", {"thin": "ThinClient", "thick": "ThickClient",
                                    "auto": "Auto"}[values["client_mode"]])
    if values["platform_version"] != old.get("platform_version"):
        version = values["platform_version"]
        if version and not re.fullmatch(r"8(?:\.\d+){0,3}(?:\.\*)?", version):
            raise ValueError("Недопустимая версия платформы")
        if version or "version" in _section_values(section):
            _set_field(section, "Version", version)


def _pairs(document, path):
    result = []
    for section in document["sections"]:
        item = _section_item(section, path)
        if item:
            result.append((item, section))
    return result


def _sync_delta(window, before, after):
    path = _primary_path(window)
    document = _read_document(path)
    pairs = _pairs(document, path)
    previous = {_local_key(b): b for b in before if not _is_group(b)}
    if len(previous) != sum(not _is_group(b) for b in before):
        raise ValueError("Неоднозначные записи без идентификатора")
    added = changed = removed = 0
    for new in after:
        if _is_group(new):
            continue
        old = previous.pop(_local_key(new), None)
        if old is not None and _snapshot(new) == _snapshot(old):
            continue
        _primary_path(window, old or new, True)
        match = _match(old, pairs) if old else None
        if match:
            ext, section = match
            if ext["_v8i_external"]:
                raise ValueError("Общая база доступна только для чтения")
            _merge(new, ext, old.get("_v8i_base") or _snapshot(old))
            _patch_section(section, new, _snapshot(ext))
            changed += 1
        else:
            if old and old.get("_v8i_base"):
                raise RuntimeError("Внешняя запись удалена. Выполните синхронизацию.")
            uid = new.get("_v8i_id") or str(uuid.uuid4())
            section = {"lines": ["", "ID=" + uid], "name": ""}
            _patch_section(section, new, {})
            document["sections"].append(section)
            added += 1
        _assign(new, _section_item(section, path), path)
    if len(previous) > 1:
        raise RuntimeError("Массовое удаление из списка 1С отменено")
    for old in previous.values():
        _primary_path(window, old)
        match = _match(old, pairs)
        if match:
            ext, section = match
            if ext["_v8i_external"] or _snapshot(ext) != old.get("_v8i_base", _snapshot(old)):
                raise RuntimeError("Удаление общей или изменённой записи отменено")
            document["sections"].remove(section)
            removed += 1
    if removed and not document["sections"]:
        document["bom"] = document["bom"] or b"\xef\xbb\xbf"
    if added or changed or removed:
        _commit(window, before, after, path, document)
    return added, changed, removed


def _local_key(item):
    return item.get("_local_id") or _sync_key(item)


def _digest(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def recover_pending(config):
    pending = config.get("_pending_v8i")
    if not pending:
        return False
    path = Path(pending["path"])
    current = _digest(path.read_bytes() if path.exists() else None)
    if current == pending["new"]:
        config["bases"] = pending["bases"]
    elif current != pending["old"]:
        raise RuntimeError("После сбоя список 1С изменился. Требуется сверка.")
    del config["_pending_v8i"]
    return True


def _commit(window, before, after, path, doc):
    # Existing config stays authoritative until the v8i rename succeeds.
    # A restart resolves an interrupted transaction using the two hashes.
    pending = {"path": str(path), "old": _digest(doc["raw"]),
               "new": _digest(_bytes(doc)), "bases": after}
    window.config["_pending_v8i"] = pending
    window.bases = before
    try:
        if not window.save_config_safe():
            raise OSError("Не удалось подготовить запись настроек")
        _write_document(path, doc)
    except Exception:
        if _digest(path.read_bytes() if path.exists() else None) == pending["old"]:
            window.config.pop("_pending_v8i", None)
        raise
    window.bases = after
    window.config.pop("_pending_v8i", None)
    window.config["bases"] = after
    if not window.save_config_safe():
        window.config["_pending_v8i"] = pending
        raise OSError("Изменения списка записаны. Требуется восстановление при запуске.")


def _save_and_reload(window):
    window.config["bases"] = window.bases
    if not window.save_config_safe():
        raise OSError("Не удалось сохранить список баз")
    window._load_bases_tree()


def _reconcile_from_v8i(window, automatic):
    flush = getattr(window, "flush_pending_tree_order", None)
    if flush:
        flush()
    path = _primary_path(window)
    if not path.exists():
        if automatic:
            return 0, 0, 0
        if any(b.get("_v8i_base") for b in window.bases):
            raise ValueError("Основной список 1С отсутствует. Создание копии отменено.")
        result = _sync_delta(window, [], copy.deepcopy(window.bases))
        _save_and_reload(window)
        return result
    pairs = _pairs(_read_document(path), path)
    merged, missing = [], []
    updated = 0
    original = window.bases
    for old in original:
        if _is_group(old) or old.get("_source_v8i", str(path)) != str(path):
            merged.append(old)
            continue
        match = _match(old, pairs)
        if not match:
            if old.get("_v8i_base") and not automatic:
                if old.get("_v8i_id") and _snapshot(old) != old["_v8i_base"]:
                    raise ValueError("Запись удалена извне и изменена локально")
                missing.append(old)
            else:
                merged.append(old)
            continue
        pairs.remove(match)
        external, _ = match
        item = dict(old)
        if old.get("_v8i_base"):
            # Older files may not represent the local presentation group.
            if not old.get("_v8i_id"):
                external["group"] = old.get("group", external["group"])
            _merge(item, external, old["_v8i_base"])
        else:
            # First import must preserve explicit local choices.
            for field, value in _snapshot(external).items():
                if field not in item:
                    item[field] = value
        _assign(item, external, path)
        merged.append(item)
        updated += item != old
    if len(missing) > 1:
        raise RuntimeError("Отменено массовое удаление. Проверьте источник списка 1С.")
    for item, _ in pairs:
        _assign(item, item, path)
        merged.append(item)
    if merged != original:
        window.bases = merged
        try:
            _save_and_reload(window)
        except Exception:
            window.bases = window.config["bases"] = original
            raise
    return len(pairs), updated, len(missing)


def _on_sync_with_1c_list(self, *_):
    _log(self, "=== Синхронизация со списком баз 1С ===")
    try:
        return _reconcile_from_v8i(self, automatic=False)
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        _log(self, f"ОШИБКА синхронизации: {message}")
        _show_error(self, "Ошибка синхронизации", message)
        return None


def _on_delete_selected_base(self, *_):
    try:
        tree_iter = self.selected_base_iter()
        if tree_iter is None:
            return

        if self.is_group_iter(tree_iter):
            _show_info(
                self,
                "Выбрана группа",
                "Клавишей Delete удаляется конкретная база. "
                "Сначала выберите строку базы внутри группы.",
            )
            return

        index = self.selected_base_index()
        if index < 0 or index >= len(self.bases):
            _log(self, "Удаление невозможно: выбранная база не найдена.")
            return

        base = self.bases[index]
        if not isinstance(base, dict) or _is_group(base):
            _log(self, "Удаление невозможно: выбрана не база.")
            return

        name = str(base.get("name") or "")
        _kind, connect = _kind_connect(base)

        if not _confirm_delete(self, name, connect):
            _log(self, f"Удаление отменено: {name}")
            return

        removed_from_v8i = bool(base.get("_v8i_base"))
        self.commit_base_changes(self.bases[:index] + self.bases[index + 1:])
        self._load_bases_tree()

        try:
            self._loading_base_credentials = True
            self.base_user.set_text("")
            self.base_password.set_text("")
        finally:
            self._loading_base_credentials = False

        if removed_from_v8i:
            _log(self, f"Удалено из Обновлятора и списка баз 1С: {name}")
        else:
            _log(
                self,
                f"Удалено из Обновлятора: {name}. "
                "В основном ibases.v8i соответствующая запись отсутствовала.",
            )

    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        _log(self, f"ОШИБКА удаления: {message}")
        _show_error(self, "Не удалось удалить базу", message)


def _on_key_press(self, _tree, event):
    # UPDATER1C_SHIFT_DELETE_KEY_HANDLER_20260711
    try:
        from gi.repository import Gdk as _u1c_Gdk
        _u1c_key_name = (_u1c_Gdk.keyval_name(event.keyval) or '').lower()
        _u1c_shift_pressed = bool(
            int(event.state)
            & int(_u1c_Gdk.ModifierType.SHIFT_MASK)
        )
        if (
            _u1c_shift_pressed
            and _u1c_key_name in ('delete', 'kp_delete')
        ):
            return _u1c_shift_delete_file_base(self)
    except Exception as _u1c_shift_delete_error:
        try:
            self._append_log(
                'Ошибка Shift+Delete: '
                f'{type(_u1c_shift_delete_error).__name__}: '
                f'{_u1c_shift_delete_error}'
            )
        except Exception:
            pass

    try:
        key_name = (Gdk.keyval_name(event.keyval) or "").lower()
        if key_name in ("delete", "kp_delete"):
            self.on_delete_selected_base_stub()
            return True
    except Exception as exc:
        _log(self, f"Ошибка обработки Delete: {type(exc).__name__}: {exc}")
    return False


def commit_base_changes(window, after):
    before = window.bases
    try:
        _sync_delta(window, before, after)
        if window.bases is not after:
            window.bases = after
            if not window.save_config_safe():
                raise OSError("Не удалось записать список баз")
    except Exception:
        if "_pending_v8i" not in window.config:
            window.bases = window.config["bases"] = before
        raise


def install(main_window_class) -> None:
    if getattr(main_window_class, "_u1c_ibases_patch_id", "") == PATCH_ID:
        return

    original_init = main_window_class.__init__

    def patched_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)

        try:
            if not getattr(self.base_tree, "_u1c_delete_key_connected", False):
                self.base_tree.connect("key-press-event", self.on_base_tree_key_press)
                self.base_tree._u1c_delete_key_connected = True
        except Exception as exc:
            _log(self, f"Не удалось подключить Delete: {type(exc).__name__}: {exc}")

        def startup_sync():
            try:
                _reconcile_from_v8i(self, automatic=True)
            except Exception as exc:
                _log(
                    self,
                    "Автосинхронизация списка баз 1С не выполнена: "
                    f"{type(exc).__name__}: {exc}",
                )
            return False

        GLib.idle_add(startup_sync)

    main_window_class.__init__ = patched_init
    main_window_class.commit_base_changes = commit_base_changes
    main_window_class.on_sync_with_1c_list = _on_sync_with_1c_list
    main_window_class.on_delete_selected_base_stub = _on_delete_selected_base
    main_window_class.on_base_tree_key_press = _on_key_press
    main_window_class._u1c_ibases_patch_id = PATCH_ID

    print(f"{PATCH_ID}: установлен")
# UPDATER1C_SHIFT_DELETE_FILE_BASE_HELPER_20260711
def _u1c_shift_delete_file_base(window):
    """
    Безвозвратно удаляет каталог выбранной файловой базы,
    затем удаляет её запись из Обновлятора и ibases.v8i.
    """
    import os
    import re
    import shutil
    import subprocess
    from pathlib import Path

    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
    except Exception as exc:
        try:
            window._append_log(
                "Shift+Delete: не удалось загрузить GTK: "
                f"{type(exc).__name__}: {exc}"
            )
        except Exception:
            pass
        return True

    def show_message(message_type, title, details):
        dialog = Gtk.MessageDialog(
            transient_for=window,
            flags=0,
            message_type=message_type,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dialog.format_secondary_text(details)
        dialog.run()
        dialog.destroy()

    try:
        tree_iter = window.selected_base_iter()
    except Exception:
        tree_iter = None

    if tree_iter is None:
        show_message(
            Gtk.MessageType.INFO,
            "База не выбрана",
            "Выделите файловую базу, которую требуется удалить.",
        )
        return True

    try:
        values = window.selected_base_values() or {}
    except Exception:
        values = {}

    try:
        if values.get("is_group") or window.is_group_iter(tree_iter):
            show_message(
                Gtk.MessageType.INFO,
                "Выбрана группа",
                "Shift+Delete применяется только к конкретной файловой базе.",
            )
            return True
    except Exception:
        pass

    try:
        index = window.selected_base_index()
    except Exception:
        index = -1

    bases = getattr(window, "bases", None)

    if (
        not isinstance(bases, list)
        or index < 0
        or index >= len(bases)
        or not isinstance(bases[index], dict)
    ):
        show_message(
            Gtk.MessageType.ERROR,
            "Не удалось определить базу",
            "Выбранная запись не найдена во внутреннем списке приложения.",
        )
        return True

    base = bases[index]
    name = str(
        base.get("name")
        or values.get("name")
        or "Без имени"
    ).strip()

    kind = str(
        base.get("kind")
        or base.get("type")
        or values.get("kind")
        or values.get("type")
        or ""
    ).strip().lower()

    connect = str(
        base.get("connect")
        or base.get("path")
        or base.get("file")
        or values.get("connect")
        or values.get("path")
        or ""
    ).strip()

    file_match = re.search(
        r'(?i)(?:^|;)\s*File\s*=\s*"((?:[^"]|"")*)"',
        connect,
    )

    if file_match:
        connect = file_match.group(1).replace('""', '"').strip()
        kind = "file"

    if not kind and connect.startswith("/"):
        kind = "file"

    if kind not in ("file", "файловая", "filesystem"):
        show_message(
            Gtk.MessageType.WARNING,
            "Удаление каталога недоступно",
            "Shift+Delete разрешён только для файловых баз.\n\n"
            f"База: {name}\n"
            f"Тип: {kind or 'не определён'}",
        )
        return True

    raw_path = Path(connect).expanduser()

    if not raw_path.is_absolute():
        show_message(
            Gtk.MessageType.ERROR,
            "Некорректный путь",
            "Путь файловой базы должен быть абсолютным.\n\n"
            f"Получено: {raw_path}",
        )
        return True

    if raw_path.is_symlink():
        show_message(
            Gtk.MessageType.ERROR,
            "Удаление заблокировано",
            "Каталог базы является символической ссылкой.\n"
            "Для безопасности удаление через Shift+Delete запрещено.\n\n"
            f"Путь: {raw_path}",
        )
        return True

    try:
        resolved = raw_path.resolve(strict=True)
    except FileNotFoundError:
        show_message(
            Gtk.MessageType.ERROR,
            "Каталог не найден",
            "Каталог выбранной файловой базы уже отсутствует.\n\n"
            f"Путь: {raw_path}",
        )
        return True
    except Exception as exc:
        show_message(
            Gtk.MessageType.ERROR,
            "Не удалось проверить путь",
            f"{type(exc).__name__}: {exc}",
        )
        return True

    if not resolved.is_dir():
        show_message(
            Gtk.MessageType.ERROR,
            "Удаление заблокировано",
            "Путь файловой базы не является каталогом.\n\n"
            f"Путь: {resolved}",
        )
        return True

    home = Path.home().resolve()

    forbidden = {
        Path("/"),
        Path("/opt"),
        Path("/usr"),
        Path("/var"),
        Path("/etc"),
        Path("/home"),
        Path("/mnt"),
        Path("/media"),
        Path("/run"),
        home,
        Path(str(Path.home() / "1c-bases")),
    }

    forbidden_resolved = set()

    for item in forbidden:
        try:
            forbidden_resolved.add(item.resolve())
        except Exception:
            forbidden_resolved.add(item)

    if resolved in forbidden_resolved or resolved.is_mount() or len(resolved.parts) < 4:
        show_message(
            Gtk.MessageType.ERROR,
            "Опасный путь",
            "Удаление этого каталога заблокировано защитой приложения.\n\n"
            f"Путь: {resolved}",
        )
        return True

    try:
        names = {
            item.name.casefold()
            for item in resolved.iterdir()
        }
    except Exception as exc:
        show_message(
            Gtk.MessageType.ERROR,
            "Не удалось прочитать каталог",
            f"{type(exc).__name__}: {exc}",
        )
        return True

    if "1cv8.1cd".casefold() not in names:
        show_message(
            Gtk.MessageType.ERROR,
            "Каталог не похож на файловую базу 1С",
            "В каталоге отсутствует файл 1Cv8.1CD.\n"
            "Для защиты от удаления произвольных данных операция отменена.\n\n"
            f"Путь: {resolved}",
        )
        return True

    try:
        process_result = subprocess.run(
            [
                "pgrep",
                "-af",
                r"/opt/1cv8/.*(1cv8|1cv8c|1cv8s|1cestart)",
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        matching_processes = [
            line
            for line in process_result.stdout.splitlines()
            if str(resolved) in line
        ]
    except Exception:
        matching_processes = []

    if matching_processes:
        show_message(
            Gtk.MessageType.ERROR,
            "База используется",
            "Обнаружен запущенный процесс 1С с этой базой.\n"
            "Закройте базу и повторите удаление.\n\n"
            + "\n".join(matching_processes[:5]),
        )
        return True

    dialog = Gtk.MessageDialog(
        transient_for=window,
        flags=0,
        message_type=Gtk.MessageType.WARNING,
        buttons=Gtk.ButtonsType.YES_NO,
        text="Безвозвратно удалить файловую базу?",
    )

    dialog.format_secondary_text(
        "Будут безвозвратно удалены:\n"
        "• каталог базы и всё его содержимое;\n"
        "• запись в Обновляторе;\n"
        "• запись в списке запуска 1С.\n\n"
        f"База: {name}\n"
        f"Каталог: {resolved}\n\n"
        "Резервная копия автоматически не создаётся."
    )

    try:
        dialog.set_default_response(Gtk.ResponseType.NO)
    except Exception:
        pass

    response = dialog.run()
    dialog.destroy()

    if response != Gtk.ResponseType.YES:
        try:
            window._append_log(
                f"Shift+Delete отменён пользователем: {name}"
            )
        except Exception:
            pass
        return True

    try:
        window._append_log(
            "=== Shift+Delete: безвозвратное удаление файловой базы ==="
        )
        window._append_log(f"База: {name}")
        window._append_log(f"Каталог: {resolved}")
    except Exception:
        pass

    try:
        shutil.rmtree(resolved)
    except Exception as exc:
        message = (
            "Не удалось удалить каталог файловой базы.\n\n"
            f"{type(exc).__name__}: {exc}\n\n"
            f"Путь: {resolved}"
        )

        try:
            window._append_log(
                "ОШИБКА Shift+Delete: "
                f"{type(exc).__name__}: {exc}"
            )
        except Exception:
            pass

        show_message(
            Gtk.MessageType.ERROR,
            "Ошибка удаления каталога",
            message,
        )
        return True

    try:
        window._append_log(
            f"Каталог файловой базы удалён: {resolved}"
        )
    except Exception:
        pass

    logical_handler = globals().get("_on_delete_selected_base")

    if not callable(logical_handler):
        logical_handler = getattr(
            window,
            "on_delete_selected_base_stub",
            None,
        )

    if not callable(logical_handler):
        show_message(
            Gtk.MessageType.WARNING,
            "Каталог удалён, но запись осталась",
            "Каталог базы удалён, однако обработчик удаления записи "
            "из приложения не найден.\n\n"
            "Нажмите обычный Delete для удаления оставшейся записи.",
        )
        return True

    # Обычный обработчик уже умеет корректно удалять запись
    # из приложения и ibases.v8i. Его подтверждение автоматически
    # принимается, поскольку пользователь уже подтвердил Shift+Delete.
    auto_confirm_installed = False
    real_message_dialog = Gtk.MessageDialog

    class _AutoYesMessageDialog:
        def __init__(self, *args, **kwargs):
            pass

        def format_secondary_text(self, *args, **kwargs):
            return None

        def set_default_response(self, *args, **kwargs):
            return None

        def set_title(self, *args, **kwargs):
            return None

        def run(self):
            return Gtk.ResponseType.YES

        def destroy(self):
            return None

        def __getattr__(self, _name):
            return lambda *args, **kwargs: None

    try:
        Gtk.MessageDialog = _AutoYesMessageDialog
        auto_confirm_installed = True
    except Exception:
        auto_confirm_installed = False

    try:
        logical_handler(window)
    except TypeError:
        # Для уже привязанного метода self передавать не нужно.
        logical_handler()
    except Exception as exc:
        try:
            window._append_log(
                "Каталог удалён, но возникла ошибка удаления записи: "
                f"{type(exc).__name__}: {exc}"
            )
        except Exception:
            pass

        show_message(
            Gtk.MessageType.WARNING,
            "Каталог удалён, но запись могла остаться",
            "Физический каталог базы уже удалён.\n"
            "При удалении записи из списков произошла ошибка:\n\n"
            f"{type(exc).__name__}: {exc}\n\n"
            "При следующем запуске отсутствующая файловая база "
            "должна быть исключена автоматически.",
        )
    finally:
        if auto_confirm_installed:
            try:
                Gtk.MessageDialog = real_message_dialog
            except Exception:
                pass

    try:
        window._append_log(
            f"Shift+Delete завершён: {name}"
        )
    except Exception:
        pass

    return True
