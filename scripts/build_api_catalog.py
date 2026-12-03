"""Build the compact API catalog (``src/ips_mcp/api_catalog.json``) from ``swagger.json``.

The catalog is a distilled index of every IPS Web API operation: 744 operations keyed by
``operation_id`` with a safe ``access`` classification (``read`` / ``write`` / ``blocked``)
and a depth-limited, cycle-safe inline expansion of each request body ``$ref``.

See ``docs/superpowers/specs/2026-12-03-ips-mcp-v0.3.0-design.md`` section 5.1 for the
classification rules.  This script has no dependencies beyond the standard library and is
deterministic, so the generated file can be drift-checked against ``swagger.json`` in tests.
"""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SWAGGER_PATH = REPO_ROOT / "swagger.json"
CATALOG_PATH = REPO_ROOT / "src" / "ips_mcp" / "api_catalog.json"

HTTP_METHODS = ("get", "post", "put", "delete", "patch")

# Verbs that, on their own, indicate a read-only POST.
READ_PREFIXES = (
    "Get",
    "Select",
    "Find",
    "Search",
    "List",
    "Exists",
    "Is",
    "Has",
    "Count",
    "Read",
    "Filter",
    "Query",
    "Can",
    "Try",
    "Check",
)

# Mutating substrings that veto a read-POST classification (checked case-insensitively).
MUTATING_SUBSTRINGS = (
    "Start",
    "Cancel",
    "Create",
    "Add",
    "Set",
    "Update",
    "Delete",
    "Remove",
    "Save",
    "Import",
    "Upload",
    "Execute",
    "Send",
    "Apply",
    "Clear",
    "Optimize",
    "Encrypt",
    "CheckOut",
    "CheckIn",
    "Commit",
    "Modify",
    "Edit",
    "Reset",
    "Lock",
    "Unlock",
    "Clone",
    "Copy",
    "Swap",
    "Sign",
    "Close",
    "Open",
    "Attach",
    "NextFileID",
)

# Audited read-POST operations whose verb does not follow the standard read prefix.
READ_POST_ALLOWLIST = {
    "Bridge_DownloadTempFile",
    "Relations_ConsistFrom",
    "Relations_EntersInVersion",
    "Documents_GetSettings",
    "Documents_GetSettingsList",
    "Settings_GetViewPrintSettings",
    "DocumentEditor_GetTextModalSettingPreview",
    "Security_CheckUpdateObjectTypeLifecycleSchemeStepSecurityAccess",
}

# Two operations in swagger.json lack an ``operationId``; give them stable synthetic IDs.
SYNTHETIC_OPERATION_IDS = {
    ("GET", "/core/api/objects/{objectId}/checkEdit"): "Objects_CheckEdit",
    ("POST", "/core/api/objects/{objectId}/setModifyContentDate"): "Objects_SetModifyContentDate",
}

# Known downloads whose 2xx response declares no content type at all.
EMPTY_CONTENT_DOWNLOADS = {"Bridge_DownloadBridgeApp", "Bridge_SaveToDisk"}

# shortcut: depth 2 (not 3) — three levels of inline expansion, plus the verbose
# Cyrillic property descriptions, push the catalog past the 600 KB budget, so deep
# DTOs are kept as ``{"$ref": "Name"}`` stubs instead of being fully inlined.
MAX_INLINE_DEPTH = 2

# Keys dropped from the inline request schema.  ``description`` is verbose IPS
# documentation (truncating it still leaves the catalog > 900 KB), while ``nullable``
# and ``additionalProperties`` are redundant boilerplate for a request-body preview.
SCHEMA_DROP_KEYS = frozenset({"description", "nullable", "additionalProperties"})


def _ref_name(ref: str) -> str:
    """Return the schema name from a ``#/components/schemas/Name`` ref."""
    return ref.rsplit("/", 1)[-1]


def _verb(operation_id: str) -> str:
    """Return the verb part of an ``operation_id`` (``Tag_Verb`` -> ``Verb``)."""
    return operation_id.split("_", 1)[1] if "_" in operation_id else operation_id


def _schema_type(schema: object, schemas: dict) -> str:
    """Resolve the JSON type of a parameter schema, defaulting to ``string``."""
    if not isinstance(schema, dict):
        return "string"
    if "type" in schema:
        return schema["type"]
    if "$ref" in schema:
        target = schemas.get(_ref_name(schema["$ref"]))
        return _schema_type(target, schemas) if target is not None else "string"
    for item in schema.get("allOf", []):
        resolved = _schema_type(item, schemas)
        if resolved != "string":
            return resolved
    return "string"


def _expand(schema: object, schemas: dict, depth: int = 0, stack: tuple = ()) -> object:
    """Inline ``$ref``s up to ``MAX_INLINE_DEPTH``, replacing deeper/cyclic refs with a stub."""
    if not isinstance(schema, dict):
        return schema
    if "$ref" in schema:
        name = _ref_name(schema["$ref"])
        if depth >= MAX_INLINE_DEPTH or name in stack:
            return {"$ref": name}
        target = schemas.get(name)
        if target is None:
            return {"$ref": name}
        return _expand(target, schemas, depth + 1, stack + (name,))
    # A single-item ``allOf`` is an alias for its item; collapse it to reduce noise.
    all_of = schema.get("allOf")
    if isinstance(all_of, list) and len(all_of) == 1 and set(schema) - {"allOf"} <= SCHEMA_DROP_KEYS:
        return _expand(all_of[0], schemas, depth, stack)
    out: dict = {}
    for key, value in schema.items():
        if key in SCHEMA_DROP_KEYS:
            continue
        if isinstance(value, dict):
            out[key] = _expand(value, schemas, depth, stack)
        elif isinstance(value, list):
            out[key] = [_expand(item, schemas, depth, stack) if isinstance(item, dict) else item for item in value]
        else:
            out[key] = value
    return out


def _params(op: dict, schemas: dict) -> tuple[list, list]:
    """Split an operation's parameters into ``(path_params, query_params)``."""
    path_params: list = []
    query_params: list = []
    for param in op.get("parameters", []):
        entry = {
            "name": param["name"],
            "required": bool(param.get("required", False)),
            "type": _schema_type(param.get("schema"), schemas),
            "description": param.get("description") or "",
        }
        (path_params if param.get("in") == "path" else query_params).append(entry)
    return path_params, query_params


def _request_schema(op: dict, schemas: dict) -> object:
    """Return the depth-limited expansion of the operation's JSON request body, or ``None``."""
    request_body = op.get("requestBody") or {}
    content = request_body.get("content") or {}
    content_type = next((ct for ct in ("application/json", "multipart/form-data") if ct in content), None)
    if content_type is None:
        content_type = next(iter(content), None)
    if content_type is None:
        return None
    schema = content[content_type].get("schema")
    return _expand(schema, schemas) if schema is not None else None


def _response_summary(op: dict) -> str:
    """Return the response DTO name (or scalar type) of the first 2xx response."""
    responses = op.get("responses", {})
    code = "200" if "200" in responses else next((c for c in responses if c.startswith("2")), None)
    if code is None:
        return ""
    content = responses[code].get("content") or {}
    content_type = next(
        (
            ct
            for ct in ("application/json", "application/octet-stream", "text/plain", "application/xml")
            if ct in content
        ),
        next(iter(content), None),
    )
    if content_type is None:
        return ""
    schema = content[content_type].get("schema")
    if not isinstance(schema, dict):
        return ""
    if "$ref" in schema:
        return _ref_name(schema["$ref"])
    return schema.get("type", "")


def _binary_response(op: dict, operation_id: str) -> bool:
    """True if a 2xx response streams binary (octet-stream / ``format: binary`` / known download)."""
    if operation_id in EMPTY_CONTENT_DOWNLOADS:
        return True
    for code, response in op.get("responses", {}).items():
        if not code.startswith("2"):
            continue
        for content_type, media in (response.get("content") or {}).items():
            if content_type == "application/octet-stream":
                return True
            if (media.get("schema") or {}).get("format") == "binary":
                return True
    return False


def _classify(
    method: str, path: str, tag: str, operation_id: str, has_multipart: bool
) -> tuple[str, str | None, str | None]:
    """Return ``(access, block_reason, risk)`` for one operation."""
    if tag in ("Auth", "Sso") or "/Auth/" in path or "/sso/" in path:
        return "blocked", "auth_managed_by_server", None
    if has_multipart:
        return "blocked", "multipart_upload_not_supported", None
    if method == "GET":
        return "read", None, None
    if method == "POST":
        verb = _verb(operation_id)
        read_post = operation_id in READ_POST_ALLOWLIST or (
            verb.startswith(READ_PREFIXES) and not any(mut.lower() in verb.lower() for mut in MUTATING_SUBSTRINGS)
        )
        if read_post:
            return "read", None, None
    risk = "normal"
    if method == "DELETE" or any(
        token.lower() in operation_id.lower() for token in ("Delete", "Remove", "Clear", "Cancel")
    ):
        risk = "destructive"
    elif tag in ("Security", "CryptoSigning") or (tag == "Settings" and "security" in operation_id.lower()):
        risk = "security"
    return "write", None, risk


def build_catalog(swagger_path: str | Path) -> dict:
    """Build the API catalog dict from ``swagger.json``."""
    with open(swagger_path, encoding="utf-8-sig") as handle:
        swagger = json.load(handle)

    schemas = swagger.get("components", {}).get("schemas", {})
    tags: set[str] = set()
    operations: dict = {}

    for path, path_item in swagger["paths"].items():
        for method in HTTP_METHODS:
            op = path_item.get(method)
            if op is None:
                continue
            tag = (op.get("tags") or [""])[0]
            tags.add(tag)
            operation_id = op.get("operationId") or SYNTHETIC_OPERATION_IDS[(method.upper(), path)]
            has_multipart = "multipart/form-data" in (op.get("requestBody") or {}).get("content", {})
            access, block_reason, risk = _classify(method.upper(), path, tag, operation_id, has_multipart)
            path_params, query_params = _params(op, schemas)

            entry: dict = {
                "operation_id": operation_id,
                "method": method.upper(),
                "path": path,
                "tag": tag,
                "summary": op.get("summary") or "",
                "access": access,
                "binary_response": _binary_response(op, operation_id),
                "path_params": path_params,
                "query_params": query_params,
                "request_schema": _request_schema(op, schemas),
                "response_summary": _response_summary(op),
            }
            if access == "blocked":
                entry["block_reason"] = block_reason
            if access == "write":
                entry["risk"] = risk
            operations[operation_id] = entry

    return {
        "openapi": swagger.get("openapi", "3.0.1"),
        "api_version": (swagger.get("info") or {}).get("version", "1.0"),
        "total_operations": len(operations),
        "tags": sorted(tags),
        "operations": operations,
    }


def main() -> None:
    """Regenerate ``src/ips_mcp/api_catalog.json`` from the bundled ``swagger.json``."""
    catalog = build_catalog(SWAGGER_PATH)
    with open(CATALOG_PATH, "w", encoding="utf-8") as handle:
        json.dump(catalog, handle, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


if __name__ == "__main__":
    main()
