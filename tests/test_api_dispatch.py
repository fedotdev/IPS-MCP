import json
import os

import pytest

from ips_mcp import ips
from ips_mcp.api_dispatch import build_api_read_tools, build_api_write_tools, load_catalog
from ips_mcp.server import WriteStore

BINARY_NOTE = "Бинарный ответ не передан в чат; повторите вызов с параметром save_to."
OVERSIZE_NOTE = "Ответ слишком большой; повторите с параметром save_to или сузьте фильтр."


def _raw(status_code=200, body=b"", content_type="application/json", filename_hint=None, saved_path=None):
    return ips.RawResponse(
        status_code=status_code,
        content_type=content_type,
        body=body,
        filename_hint=filename_hint,
        sha256="",
        saved_path=saved_path,
        size_bytes=len(body),
    )


class _FakeClient:
    def __init__(self):
        self.raw_calls = []
        self.mutation_calls = []
        self.raw_handler = lambda method, path, kw: None
        self.mut_handler = lambda method, path, kw: None

    def request_raw(self, method, path, **kw):
        self.raw_calls.append((method, path, kw))
        return self.raw_handler(method, path, kw)

    def mutation_raw(self, method, path, **kw):
        self.mutation_calls.append((method, path, kw))
        return self.mut_handler(method, path, kw)


def _tools(client, store=None, download_dir=".", max_download_bytes=50 * 1024 * 1024, max_response_chars=200_000):
    tools = build_api_read_tools(
        client,
        download_dir=download_dir,
        max_download_bytes=max_download_bytes,
        max_response_chars=max_response_chars,
    )
    if store is not None:
        tools += build_api_write_tools(
            client,
            store,
            download_dir=download_dir,
            max_download_bytes=max_download_bytes,
            max_response_chars=max_response_chars,
        )
    return {t["name"]: t for t in tools}


def test_api_search_filters_and_pagination():
    catalog = load_catalog()
    ops = catalog["operations"]
    tools = _tools(_FakeClient())

    by_tag = tools["ips_api_search"]["call"]({"tag": "ImBase", "page_size": 100})
    assert by_tag["total"] == sum(1 for o in ops.values() if o["tag"] == "ImBase")
    assert all(it["tag"] == "ImBase" for it in by_tag["items"])
    assert by_tag["page"] == 1
    assert by_tag["page_size"] == 100

    by_method = tools["ips_api_search"]["call"]({"method": "GET", "page_size": 100})
    assert by_method["total"] == sum(1 for o in ops.values() if o["method"] == "GET")
    assert all(it["method"] == "GET" for it in by_method["items"])

    by_access = tools["ips_api_search"]["call"]({"access": "blocked", "page_size": 100})
    assert by_access["total"] == sum(1 for o in ops.values() if o["access"] == "blocked")
    assert all(it["access"] == "blocked" for it in by_access["items"])

    by_query = tools["ips_api_search"]["call"]({"query": "imbase", "page_size": 100})
    assert by_query["total"] >= 1
    assert all(
        "imbase" in (it["operation_id"] + it["path"] + it["summary"] + it["tag"]).lower() for it in by_query["items"]
    )

    paged = tools["ips_api_search"]["call"]({"page": 2, "page_size": 5})
    assert paged["page"] == 2
    assert paged["page_size"] == 5
    assert len(paged["items"]) <= 5
    assert paged["has_more"] is True
    assert paged["total"] == len(ops)

    # available_tags возвращается при пустых query и tag
    discovery = tools["ips_api_search"]["call"]({})
    assert discovery["available_tags"] == catalog["tags"]
    assert "available_tags" not in tools["ips_api_search"]["call"]({"tag": "ImBase"})


def test_api_describe_returns_full_spec_and_404_on_unknown():
    tools = _tools(_FakeClient())
    card = tools["ips_api_describe"]["call"]({"operation_id": "Files_GetObjectFileByBlobId"})
    assert card["binary_response"] is True
    assert card["path"] == "/core/api/files/objects/{objectId}/files/{blobId}"
    assert [p["name"] for p in card["path_params"]] == ["objectId", "blobId"]
    assert "save_to_hint" in card

    plain = tools["ips_api_describe"]["call"]({"operation_id": "Objects_GetObject"})
    assert plain["request_schema"] is None
    assert plain["binary_response"] is False
    assert "save_to_hint" not in plain

    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_describe"]["call"]({"operation_id": "Nope_DoesNotExist"})
    assert err.value.status == 404


def test_api_call_read_only_enforcement():
    client = _FakeClient()
    client.raw_handler = lambda m, p, kw: _raw(200, body=b'{"a": 1}')
    tools = _tools(client)

    result = tools["ips_api_call"]["call"]({"operation_id": "Objects_GetObject", "path_params": {"objectId": 1}})
    assert result["result"] == {"a": 1}
    assert len(client.raw_calls) == 1

    # audited read-POST разрешён
    tools["ips_api_call"]["call"]({"operation_id": "Bridge_DownloadTempFile"})
    assert len(client.raw_calls) == 2

    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_call"]["call"]({"operation_id": "Archives_CanApplySettings"})
    assert err.value.status == 403
    assert "ips_api_prepare" in err.value.detail

    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_call"]["call"]({"operation_id": "Auth_Authenticate"})
    assert err.value.status == 403
    assert "auth_managed_by_server" in err.value.detail

    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_call"]["call"]({"operation_id": "Files_AddObjectFile", "path_params": {"objectId": 1}})
    assert err.value.status == 403
    assert "multipart_upload_not_supported" in err.value.detail

    # отклонения не доходят до HTTP
    assert len(client.raw_calls) == 2


def test_api_call_path_param_validation_and_encoding():
    client = _FakeClient()
    client.raw_handler = lambda m, p, kw: _raw(200, body=b"{}")
    tools = _tools(client)

    # отсутствует обязательный path-параметр
    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_call"]["call"]({"operation_id": "Objects_GetObject"})
    assert err.value.status == 400
    assert client.raw_calls == []

    # лишний ключ
    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_call"]["call"]({"operation_id": "Objects_GetObject", "path_params": {"objectId": 1, "extra": 2}})
    assert err.value.status == 400
    assert client.raw_calls == []

    # bool для integer-параметра
    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_call"]["call"]({"operation_id": "Objects_GetObject", "path_params": {"objectId": True}})
    assert err.value.status == 400
    assert client.raw_calls == []

    # спецсимволы URL-кодируются
    tools["ips_api_call"]["call"](
        {
            "operation_id": "Files_GetObjectFileByName",
            "path_params": {"objectId": 1, "fileName": "a/b?c#d"},
        }
    )
    assert client.raw_calls[0][1] == "/core/api/files/objects/1/files/byName/a%2Fb%3Fc%23d"


def test_api_call_save_to_download_and_traversal_protection(tmp_path):
    client = _FakeClient()

    def save_handler(method, path, kw):
        return _raw(200, body=b"", content_type="application/octet-stream", saved_path=kw.get("save_path"))

    client.raw_handler = save_handler
    tools = _tools(client, download_dir=str(tmp_path))

    result = tools["ips_api_call"]["call"](
        {
            "operation_id": "Files_GetObjectFileByBlobId",
            "path_params": {"objectId": 1, "blobId": 2},
            "save_to": "exports/doc.bin",
        }
    )
    assert result["saved_path"] == str(tmp_path / "exports" / "doc.bin")
    assert client.raw_calls[0][2]["save_path"] == str(tmp_path / "exports" / "doc.bin")

    # traversal: .. / абсолютный / Windows drive / каталог — все без HTTP
    subdir = tmp_path / "existing_dir"
    subdir.mkdir()
    for bad in ("../escape", "/abs/path", "C:\\abs", "\\\\host\\share", ".", "existing_dir"):
        client = _FakeClient()
        client.raw_handler = save_handler
        tools = _tools(client, download_dir=str(tmp_path))
        with pytest.raises(ips.IpsError) as err:
            tools["ips_api_call"]["call"](
                {
                    "operation_id": "Files_GetObjectFileByBlobId",
                    "path_params": {"objectId": 1, "blobId": 2},
                    "save_to": bad,
                    "overwrite": True,
                }
            )
        assert err.value.status == 400, bad
        assert client.raw_calls == [], bad

    # symlink внутри download_dir, уходящий наружу
    outside = (tmp_path / ".." / "dispatch_outside").resolve()
    outside.mkdir(exist_ok=True)
    link = tmp_path / "link"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink недоступен")

    client = _FakeClient()
    client.raw_handler = save_handler
    tools = _tools(client, download_dir=str(tmp_path))
    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_call"]["call"](
            {
                "operation_id": "Files_GetObjectFileByBlobId",
                "path_params": {"objectId": 1, "blobId": 2},
                "save_to": "link/escape.bin",
            }
        )
    assert err.value.status == 400
    assert client.raw_calls == []

    # существующий файл: overwrite=False -> 409, overwrite=True -> проходит
    existing = tmp_path / "exists.bin"
    existing.write_bytes(b"x")
    client = _FakeClient()
    client.raw_handler = save_handler
    tools = _tools(client, download_dir=str(tmp_path))
    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_call"]["call"](
            {
                "operation_id": "Files_GetObjectFileByBlobId",
                "path_params": {"objectId": 1, "blobId": 2},
                "save_to": "exists.bin",
            }
        )
    assert err.value.status == 409
    assert client.raw_calls == []

    tools["ips_api_call"]["call"](
        {
            "operation_id": "Files_GetObjectFileByBlobId",
            "path_params": {"objectId": 1, "blobId": 2},
            "save_to": "exists.bin",
            "overwrite": True,
        }
    )
    assert len(client.raw_calls) == 1


def test_api_call_handles_json_text_empty_binary_and_oversized():
    client = _FakeClient()
    tools = _tools(client, max_response_chars=100)

    # JSON
    client.raw_handler = lambda m, p, kw: _raw(200, body=b'{"a": 1}')
    result = tools["ips_api_call"]["call"]({"operation_id": "Objects_GetObject", "path_params": {"objectId": 1}})
    assert result["result"] == {"a": 1}

    # oversized JSON
    big = json.dumps({"data": "x" * 500}).encode()
    client.raw_handler = lambda m, p, kw: _raw(200, body=big)
    result = tools["ips_api_call"]["call"]({"operation_id": "Objects_GetObject", "path_params": {"objectId": 1}})
    assert result["truncated"] is True
    assert result["size_bytes"] == len(big)
    assert result["preview"] == big.decode()[:4000]
    assert result["note"] == OVERSIZE_NOTE
    assert "result" not in result

    # text
    client.raw_handler = lambda m, p, kw: _raw(200, body=b"hello", content_type="text/plain")
    result = tools["ips_api_call"]["call"]({"operation_id": "Objects_GetObject", "path_params": {"objectId": 1}})
    assert result["text"] == "hello"
    assert result["content_type"] == "text/plain"

    # JSON null не должен падать в binary note
    client.raw_handler = lambda m, p, kw: _raw(200, body=b"null", content_type="application/json")
    result = tools["ips_api_call"]["call"]({"operation_id": "Objects_GetObject", "path_params": {"objectId": 1}})
    assert result == {"operation_id": "Objects_GetObject", "status_code": 200, "result": None}

    # empty 204
    client.raw_handler = lambda m, p, kw: _raw(204, body=b"")
    result = tools["ips_api_call"]["call"]({"operation_id": "Objects_GetObject", "path_params": {"objectId": 1}})
    assert result["result"] is None

    # binary без save_to — байты не отдаются
    client.raw_handler = lambda m, p, kw: _raw(
        200, body=b"\x89PNG\x00\x01", content_type="application/octet-stream", filename_hint="x.png"
    )
    result = tools["ips_api_call"]["call"](
        {"operation_id": "Files_GetObjectFileByBlobId", "path_params": {"objectId": 1, "blobId": 2}}
    )
    assert result["note"] == BINARY_NOTE
    assert result["filename_hint"] == "x.png"
    assert result["size_bytes"] == 6
    assert "PNG" not in json.dumps(result)


def test_api_prepare_and_commit_two_phase_once_no_retry(tmp_path):
    client = _FakeClient()
    store = WriteStore()
    tools = _tools(client, store=store, download_dir=str(tmp_path))

    # prepare write-операции: preview без HTTP
    preview = tools["ips_api_prepare"]["call"]({"operation_id": "Bridge_AddOrUpdateSettingsXml"})
    assert preview["preview"]["action"] == "api_write"
    assert preview["preview"]["operation_id"] == "Bridge_AddOrUpdateSettingsXml"
    assert "request_id" in preview
    assert client.raw_calls == [] and client.mutation_calls == []

    # risk: destructive / security
    destructive = tools["ips_api_prepare"]["call"]({"operation_id": "AtributeHistory_DeleteHistory"})
    assert destructive["preview"]["risk"] == "destructive"
    security = tools["ips_api_prepare"]["call"]({"operation_id": "CryptoSigning_CreateCryptoSign"})
    assert security["preview"]["risk"] == "security"

    # read -> 400, blocked -> 403
    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_prepare"]["call"]({"operation_id": "Objects_GetObject", "path_params": {"objectId": 1}})
    assert err.value.status == 400

    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_prepare"]["call"]({"operation_id": "Auth_Authenticate"})
    assert err.value.status == 403
    assert "auth_managed_by_server" in err.value.detail

    # commit: ровно один mutation_raw, повтор -> 409
    client.mut_handler = lambda m, p, kw: _raw(200, body=b'{"ok": true}')
    ok = tools["ips_api_commit"]["call"]({"request_id": preview["request_id"]})
    assert ok["operation"] == "api_write"
    assert ok["status"] == "ok"
    assert ok["status_code"] == 200
    assert ok["result"] == {"ok": True}
    assert len(client.mutation_calls) == 1

    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_commit"]["call"]({"request_id": preview["request_id"]})
    assert err.value.status == 409
    assert len(client.mutation_calls) == 1

    # network/5xx -> status unknown, без повторов
    def failing(method, path, kw):
        raise ips.IpsError(0, "таймаут", path)

    rid = tools["ips_api_prepare"]["call"]({"operation_id": "Bridge_AddOrUpdateSettingsXml"})["request_id"]
    client.mut_handler = failing
    calls_before = len(client.mutation_calls)
    unknown = tools["ips_api_commit"]["call"]({"request_id": rid})
    assert unknown["status"] == "unknown"
    assert unknown["operation"] == "api_write"
    assert "сверьте" in unknown["guidance"]
    assert len(client.mutation_calls) == calls_before + 1

    # 4xx -> IpsError
    rid = tools["ips_api_prepare"]["call"]({"operation_id": "Bridge_AddOrUpdateSettingsXml"})["request_id"]

    def forbidden(method, path, kw):
        raise ips.IpsError(403, "нет прав", path)

    client.mut_handler = forbidden
    calls_before = len(client.mutation_calls)
    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_commit"]["call"]({"request_id": rid})
    assert err.value.status == 403
    assert len(client.mutation_calls) == calls_before + 1


def test_api_commit_oserror_returns_unknown_not_crash(tmp_path):
    client = _FakeClient()
    store = WriteStore()
    tools = _tools(client, store=store, download_dir=str(tmp_path))

    rid = tools["ips_api_prepare"]["call"]({"operation_id": "Bridge_AddOrUpdateSettingsXml"})["request_id"]

    def disk_error(method, path, kw):
        raise OSError("disk full")

    client.mut_handler = disk_error
    unknown = tools["ips_api_commit"]["call"]({"request_id": rid})
    assert unknown["status"] == "unknown"
    assert unknown["operation"] == "api_write"
    assert "OSError" in unknown["detail"]
    assert "сверьте" in unknown["guidance"]


def test_api_call_malformed_json_gets_invalid_json_note():
    client = _FakeClient()
    tools = _tools(client)

    # невалидный JSON на не-бинарном endpoint -> note про невалидный JSON, а не бинарный
    client.raw_handler = lambda m, p, kw: _raw(200, body=b"{not json", content_type="application/json")
    result = tools["ips_api_call"]["call"]({"operation_id": "Objects_GetObject", "path_params": {"objectId": 1}})
    assert result["note"] == "Ответ заявлен как JSON, но содержит невалидный JSON."
    assert result["status_code"] == 200
    assert result["content_type"] == "application/json"
    assert result["size_bytes"] == len(b"{not json")
    assert BINARY_NOTE not in result.get("note", "")

    # невалидный UTF-8 на не-бинарном endpoint -> note про UTF-8
    client.raw_handler = lambda m, p, kw: _raw(200, body=b"\xff\xfe", content_type="application/json")
    result = tools["ips_api_call"]["call"]({"operation_id": "Objects_GetObject", "path_params": {"objectId": 1}})
    assert result["note"] == "Ответ заявлен как JSON, но содержит невалидный UTF-8."


def test_api_call_binary_json_content_type_falls_through_to_binary_note():
    client = _FakeClient()
    client.raw_handler = lambda m, p, kw: _raw(
        200, body=b"\x89PNG\x00\x01", content_type="application/json", filename_hint="x.bin"
    )
    tools = _tools(client)
    result = tools["ips_api_call"]["call"](
        {"operation_id": "Files_GetObjectFileByBlobId", "path_params": {"objectId": 1, "blobId": 2}}
    )
    assert result["note"] == BINARY_NOTE
    assert result["filename_hint"] == "x.bin"
    assert result["size_bytes"] == 6


def test_api_dispatch_schemas_follow_v02_standard():
    client = _FakeClient()
    store = WriteStore()
    tools = _tools(client, store=store)
    names = ["ips_api_search", "ips_api_describe", "ips_api_call", "ips_api_prepare", "ips_api_commit"]
    assert set(tools) == set(names)

    for name in names:
        schema = tools[name]["inputSchema"]
        assert schema["additionalProperties"] is False, name
        assert schema["type"] == "object", name

    search = tools["ips_api_search"]["inputSchema"]["properties"]
    assert search["page"]["minimum"] == 1
    assert search["page_size"]["minimum"] == 1
    assert search["page_size"]["maximum"] == 100
    assert set(search["method"]["enum"]) == {"GET", "POST", "PUT", "DELETE", "PATCH"}
    assert set(search["access"]["enum"]) == {"read", "write", "blocked"}

    commit = tools["ips_api_commit"]["inputSchema"]["properties"]
    assert commit["request_id"]["minLength"] == 1


def test_api_commit_rejects_foreign_kind_and_bad_args(tmp_path):
    client = _FakeClient()
    store = WriteStore()
    tools = _tools(client, store=store, download_dir=str(tmp_path))

    foreign_rid = store.put({"kind": "create", "payload": {}})
    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_commit"]["call"]({"request_id": foreign_rid})
    assert err.value.status == 409
    assert client.mutation_calls == []

    with pytest.raises(ips.IpsError) as err:
        tools["ips_api_call"]["call"]({"operation_id": "Objects_GetObject", "path_params": ["bad"]})
    assert err.value.status == 400
