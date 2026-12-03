"""Мета-диспетчер IPS Web API: поиск, описание и выполнение операций каталога.

Реализует 5 компактных MCP-инструментов поверх ``src/ips_mcp/api_catalog.json``
и методов ``IpsClient.request_raw`` / ``IpsClient.mutation_raw``:

* read (регистрируются всегда): ``ips_api_search``, ``ips_api_describe``, ``ips_api_call``;
* write (только при ``IPS_ENABLE_WRITE=true``): ``ips_api_prepare``, ``ips_api_commit``.
"""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any

from .ips import IpsError

_CATALOG: dict | None = None
_UNSET = object()

_BINARY_NOTE = "Бинарный ответ не передан в чат; повторите вызов с параметром save_to."
_OVERSIZE_NOTE = "Ответ слишком большой; повторите с параметром save_to или сузьте фильтр."
_UNKNOWN_GUIDANCE = "Мутация могла выполниться в IPS; сверьте состояние read-only и не повторяйте вслепую."

_CALL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "operation_id": {"type": "string"},
        "path_params": {"type": "object"},
        "query_params": {"type": "object"},
        "body": {},
        "save_to": {"type": "string"},
        "overwrite": {"type": "boolean", "default": False},
    },
    "required": ["operation_id"],
}


def load_catalog() -> dict:
    """Загружает каталог операций (кэш в модуле) из ``api_catalog.json`` рядом с этим файлом."""
    global _CATALOG
    catalog = _CATALOG
    if catalog is None:
        catalog = json.loads(Path(__file__).with_name("api_catalog.json").read_text(encoding="utf-8"))
        _CATALOG = catalog
    return catalog


def _tool(name: str, description: str, schema: dict, call: Any) -> dict:
    return {"name": name, "description": description, "inputSchema": schema, "call": call}


def _op(operation_id: Any, where: str) -> dict:
    if not isinstance(operation_id, str) or not operation_id.strip():
        raise IpsError(400, "operation_id должен быть непустой строкой", where)
    op = load_catalog()["operations"].get(operation_id)
    if op is None:
        raise IpsError(404, f"неизвестный operation_id: {operation_id}", where)
    return op


def _expand_path(op: dict, path_params: Any) -> str:
    """Подставляет path-параметры в шаблон пути, кодируя значения через quote(..., safe="")."""
    declared = {p["name"]: p for p in op["path_params"]}
    if path_params is None:
        path_params = {}
    if not isinstance(path_params, dict):
        raise IpsError(400, "path_params должен быть объектом (dict)", op["path"])
    missing = [name for name, param in declared.items() if param["required"] and name not in path_params]
    if missing:
        raise IpsError(400, f"отсутствуют обязательные path-параметры: {', '.join(missing)}", op["path"])
    unknown = [key for key in path_params if key not in declared]
    if unknown:
        raise IpsError(400, f"неизвестные path-параметры: {', '.join(unknown)}", op["path"])
    for name, value in path_params.items():
        if declared[name]["type"] == "integer" and isinstance(value, bool):
            raise IpsError(400, f"path-параметр {name} не должен быть boolean", op["path"])
    path = op["path"]
    for name, value in path_params.items():
        path = path.replace("{" + name + "}", urllib.parse.quote(str(value), safe=""))
    return path


def _resolve_save_path(download_dir: str, save_to: Any, overwrite: bool) -> str:
    """Валидирует относительный путь save_to внутри download_dir; возвращает абсолютный путь."""
    if not isinstance(save_to, str) or not save_to.strip():
        raise IpsError(400, "save_to должен быть непустым относительным путём", "/write/download")
    if save_to.startswith(("/", "\\")) or (len(save_to) >= 2 and save_to[0].isalpha() and save_to[1] == ":"):
        raise IpsError(400, "save_to должен быть относительным путём внутри каталога загрузок", "/write/download")
    if ".." in Path(save_to).parts:
        raise IpsError(400, "save_to не должен содержать '..'", "/write/download")
    base = Path(download_dir).resolve()
    target = (base / save_to).resolve()
    if not target.is_relative_to(base):
        raise IpsError(400, "save_to выходит за пределы каталога загрузок", "/write/download")
    if target == base or target.is_dir():
        raise IpsError(400, "save_to должен указывать на файл внутри каталога загрузок", "/write/download")
    if target.exists() and not overwrite:
        raise IpsError(409, f"файл {save_to} уже существует (overwrite=false)", "/write/download")
    return str(target)


def _format_response(operation_id: str, resp: Any, max_response_chars: int, binary_response: bool) -> dict:
    """Нормализует RawResponse в компактный dict без сырых байтов."""
    code = resp.status_code
    body: bytes = resp.body
    content_type = (resp.content_type or "").strip()
    ct = content_type.split(";")[0].strip().lower()

    if code == 204 or len(body) == 0:
        return {"operation_id": operation_id, "status_code": code, "result": None}

    is_text = ct.startswith("text/") or ct == "application/xml" or ct.endswith("+xml")
    is_json_ct = ct == "application/json" or ct.endswith("+json")

    if not is_text:
        if is_json_ct or not binary_response:
            parsed: Any = _UNSET
            try:
                parsed = json.loads(body.decode("utf-8"))
            except UnicodeDecodeError:
                if is_json_ct and not binary_response:
                    return {
                        "operation_id": operation_id,
                        "status_code": code,
                        "content_type": content_type,
                        "size_bytes": len(body),
                        "note": "Ответ заявлен как JSON, но содержит невалидный UTF-8.",
                    }
            except ValueError:
                if is_json_ct and not binary_response:
                    return {
                        "operation_id": operation_id,
                        "status_code": code,
                        "content_type": content_type,
                        "size_bytes": len(body),
                        "note": "Ответ заявлен как JSON, но содержит невалидный JSON.",
                    }
            if parsed is not _UNSET:
                size = len(body)
                if size > max_response_chars:
                    return {
                        "operation_id": operation_id,
                        "status_code": code,
                        "truncated": True,
                        "size_bytes": size,
                        "preview": body.decode("utf-8", "replace")[:4000],
                        "note": _OVERSIZE_NOTE,
                    }
                return {"operation_id": operation_id, "status_code": code, "result": parsed}

    if is_text:
        text = body.decode("utf-8", "replace")
        if len(body) > max_response_chars:
            return {
                "operation_id": operation_id,
                "status_code": code,
                "content_type": content_type,
                "truncated": True,
                "size_bytes": len(body),
                "preview": text[:4000],
                "note": _OVERSIZE_NOTE,
            }
        return {"operation_id": operation_id, "status_code": code, "content_type": content_type, "text": text}

    return {
        "operation_id": operation_id,
        "status_code": code,
        "content_type": content_type,
        "size_bytes": len(body),
        "filename_hint": resp.filename_hint,
        "note": _BINARY_NOTE,
    }


def _search(args: dict) -> dict:
    catalog = load_catalog()
    ops = list(catalog["operations"].values())
    query = (args.get("query") or "").strip().lower()
    tag = args.get("tag")
    method = args.get("method")
    access = args.get("access")

    if query:
        ops = [
            op
            for op in ops
            if query in op["operation_id"].lower()
            or query in op["path"].lower()
            or query in op["summary"].lower()
            or query in op["tag"].lower()
        ]
    if tag:
        ops = [op for op in ops if op["tag"] == tag]
    if method:
        ops = [op for op in ops if op["method"] == method]
    if access:
        ops = [op for op in ops if op["access"] == access]

    items = sorted(ops, key=lambda op: op["operation_id"])
    total = len(items)
    page = max(1, args.get("page") or 1)
    page_size = max(1, min(args.get("page_size") or 20, 100))
    start = (page - 1) * page_size

    def item(op: dict) -> dict:
        entry = {
            "operation_id": op["operation_id"],
            "method": op["method"],
            "path": op["path"],
            "tag": op["tag"],
            "access": op["access"],
            "binary_response": op["binary_response"],
            "summary": op["summary"],
        }
        if "risk" in op:
            entry["risk"] = op["risk"]
        return entry

    result = {
        "items": [item(op) for op in items[start : start + page_size]],
        "total": total,
        "page": page,
        "page_size": page_size,
        "has_more": start + page_size < total,
    }
    if not query and not tag:
        result["available_tags"] = catalog["tags"]
    return result


def _describe(args: dict) -> dict:
    op = _op(args.get("operation_id"), "/api/describe")
    card = dict(op)
    if card.get("binary_response"):
        card["save_to_hint"] = (
            "Бинарный ответ: передайте save_to (относительный путь в каталоге загрузок), чтобы сохранить файл на диск."
        )
    return card


def _in_memory_cap(max_download_bytes: int, max_response_chars: int) -> int:
    return min(max_download_bytes, max_response_chars * 4 + 4096)


def _call(client: Any, download_dir: str, max_download_bytes: int, max_response_chars: int, args: dict) -> dict:
    op = _op(args.get("operation_id"), "/api/call")
    if op["access"] == "blocked":
        raise IpsError(403, f"операция заблокирована ({op.get('block_reason')})", "/api/call")
    if op["access"] != "read":
        raise IpsError(
            403,
            "операция изменяет данные IPS; используйте ips_api_prepare + ips_api_commit при IPS_ENABLE_WRITE=true",
            "/api/call",
        )
    path = _expand_path(op, args.get("path_params"))
    save_to = args.get("save_to")
    save_path = _resolve_save_path(download_dir, save_to, args.get("overwrite", False)) if save_to is not None else None
    max_bytes = max_download_bytes if save_path is not None else _in_memory_cap(max_download_bytes, max_response_chars)
    resp = client.request_raw(
        op["method"],
        path,
        params=args.get("query_params") or None,
        json=args.get("body"),
        save_path=save_path,
        max_bytes=max_bytes,
    )
    if save_path is not None:
        return {
            "operation_id": op["operation_id"],
            "status_code": resp.status_code,
            "saved_path": resp.saved_path,
            "size_bytes": resp.size_bytes,
            "content_type": resp.content_type,
            "sha256": resp.sha256,
        }
    return _format_response(op["operation_id"], resp, max_response_chars, op.get("binary_response", False))


def _prepare(store: Any, download_dir: str, args: dict) -> dict:
    op = _op(args.get("operation_id"), "/api/prepare")
    if op["access"] == "blocked":
        raise IpsError(403, f"операция заблокирована ({op.get('block_reason')})", "/api/prepare")
    if op["access"] != "write":
        raise IpsError(400, "read-операция: вызывайте напрямую через ips_api_call", "/api/prepare")
    path = _expand_path(op, args.get("path_params"))
    save_to = args.get("save_to")
    if save_to is not None:
        _resolve_save_path(download_dir, save_to, args.get("overwrite", False))
    record = {
        "kind": "api_call",
        "operation_id": op["operation_id"],
        "method": op["method"],
        "path": path,
        "query_params": args.get("query_params"),
        "body": args.get("body"),
        "save_to": save_to,
        "overwrite": bool(args.get("overwrite", False)),
        "risk": op.get("risk"),
        "binary_response": op.get("binary_response", False),
    }
    request_id = store.put(record)
    return {
        "request_id": request_id,
        "preview": {
            "action": "api_write",
            "operation_id": op["operation_id"],
            "method": op["method"],
            "path": path,
            "query_params": args.get("query_params"),
            "body": args.get("body"),
            "risk": op.get("risk"),
            "save_to": save_to,
            "note": "Операция НЕ выполнена. Подтверждение разовое: вызовите ips_api_commit с request_id.",
        },
    }


def _commit(
    client: Any,
    store: Any,
    download_dir: str,
    max_download_bytes: int,
    max_response_chars: int,
    args: dict,
) -> dict:
    request_id = args.get("request_id")
    if not isinstance(request_id, str) or not request_id:
        raise IpsError(400, "request_id должен быть непустой строкой", "/api/commit")
    record = store.take(request_id)
    if not record or record.get("kind") != "api_call":
        raise IpsError(409, "подтверждение отсутствует или уже использовано (once)", "/api/commit")
    save_to = record.get("save_to")
    save_path = (
        _resolve_save_path(download_dir, save_to, record.get("overwrite", False)) if save_to is not None else None
    )
    max_bytes = max_download_bytes if save_path is not None else _in_memory_cap(max_download_bytes, max_response_chars)
    try:
        resp = client.mutation_raw(
            record["method"],
            record["path"],
            params=record.get("query_params") or None,
            json=record.get("body"),
            save_path=save_path,
            max_bytes=max_bytes,
        )
    except (IpsError, OSError) as exc:
        if isinstance(exc, OSError) or exc.status == 0 or exc.status >= 500:
            return {
                "operation": "api_write",
                "operation_id": record["operation_id"],
                "status": "unknown",
                "detail": f"{type(exc).__name__}: {exc}" if isinstance(exc, OSError) else str(exc),
                "guidance": _UNKNOWN_GUIDANCE,
            }
        raise
    if save_path is not None:
        return {
            "operation": "api_write",
            "operation_id": record["operation_id"],
            "status": "ok",
            "status_code": resp.status_code,
            "saved_path": resp.saved_path,
            "size_bytes": resp.size_bytes,
            "content_type": resp.content_type,
            "sha256": resp.sha256,
        }
    return {
        "operation": "api_write",
        "status": "ok",
        **_format_response(record["operation_id"], resp, max_response_chars, record.get("binary_response", False)),
    }


def build_api_read_tools(
    client: Any,
    *,
    download_dir: str,
    max_download_bytes: int,
    max_response_chars: int = 200_000,
) -> list[dict]:
    """Read-инструменты диспетчера: ips_api_search, ips_api_describe, ips_api_call."""
    return [
        _tool(
            "ips_api_search",
            "Поиск по каталогу операций IPS Web API (по тексту, тегу, HTTP-методу, классу доступа) с пагинацией.",
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "query": {"type": "string"},
                    "tag": {"type": "string"},
                    "method": {"type": "string", "enum": ["GET", "POST", "PUT", "DELETE", "PATCH"]},
                    "access": {"type": "string", "enum": ["read", "write", "blocked"]},
                    "page": {"type": "integer", "minimum": 1},
                    "page_size": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                },
            },
            _search,
        ),
        _tool(
            "ips_api_describe",
            "Полная карточка одной операции IPS Web API: путь, параметры, схема запроса/ответа, класс доступа.",
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {"operation_id": {"type": "string"}},
                "required": ["operation_id"],
            },
            _describe,
        ),
        _tool(
            "ips_api_call",
            "Выполнить read-операцию IPS Web API (только GET и read-POST). Бинарные ответы сохраняйте через save_to.",
            _CALL_SCHEMA,
            lambda args: _call(client, download_dir, max_download_bytes, max_response_chars, args),
        ),
    ]


def build_api_write_tools(
    client: Any,
    store: Any,
    *,
    download_dir: str,
    max_download_bytes: int,
    max_response_chars: int = 200_000,
) -> list[dict]:
    """Write-инструменты диспетчера: ips_api_prepare, ips_api_commit (только при IPS_ENABLE_WRITE=true)."""
    return [
        _tool(
            "ips_api_prepare",
            "Сформировать preview write-операции IPS Web API без записи; возвращает одноразовый request_id.",
            _CALL_SCHEMA,
            lambda args: _prepare(store, download_dir, args),
        ),
        _tool(
            "ips_api_commit",
            "Однократно выполнить подготовленную write-операцию (ровно один запрос, без повторов).",
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {"request_id": {"type": "string", "minLength": 1}},
                "required": ["request_id"],
            },
            lambda args: _commit(client, store, download_dir, max_download_bytes, max_response_chars, args),
        ),
    ]
