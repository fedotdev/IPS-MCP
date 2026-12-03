import hashlib
import json
import os

import httpx

from ips_mcp import ips


class _ChunkStream(httpx.SyncByteStream):
    """Поток из нескольких чанков для эмуляции стримингового ответа."""

    def __init__(self, chunks):
        self._chunks = list(chunks)

    def __iter__(self):
        yield from self._chunks


def handler_with(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_request_raw_streams_to_file_atomically_with_sha256(tmp_path):
    data = b"\x00\x01\x02binary-data-for-sha"
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(
            200,
            headers={
                "Content-Disposition": 'attachment; filename="doc.bin"',
                "Content-Type": "application/octet-stream",
            },
            stream=_ChunkStream([data[:8], data[8:]]),
        )

    c = ips.IpsClient("http://x", "u", "p")
    c._token = "t"
    c._http = handler_with(handler)
    save_path = tmp_path / "doc.bin"
    result = c.request_raw("GET", "/core/api/files/1", save_path=save_path)

    assert result.status_code == 200
    assert result.body == b""
    assert result.saved_path == str(save_path)
    assert result.filename_hint == "doc.bin"
    assert result.content_type == "application/octet-stream"
    assert result.size_bytes == len(data)
    assert result.sha256 == hashlib.sha256(data).hexdigest()
    assert save_path.read_bytes() == data
    assert not os.path.exists(str(save_path) + ".tmp")
    assert calls == ["/core/api/files/1"]


def test_request_raw_enforces_max_bytes_and_cleans_tmp(tmp_path):
    def handler(request):
        return httpx.Response(200, stream=_ChunkStream([b"x" * 60, b"x" * 60]))

    c = ips.IpsClient("http://x", "u", "p")
    c._token = "t"
    c._http = handler_with(handler)
    save_path = tmp_path / "big.bin"
    try:
        c.request_raw("GET", "/core/api/files/1", max_bytes=100, save_path=save_path)
    except ips.IpsError as e:
        assert e.status == 413
    else:
        raise AssertionError("ожидали IpsError 413")
    assert not save_path.exists()
    assert not os.path.exists(str(save_path) + ".tmp")


def test_request_raw_retries_429_and_500_on_read():
    sleeps = []
    responses = iter(
        [
            httpx.Response(429, headers={"retry-after": "1"}),
            httpx.Response(500),
            httpx.Response(200, stream=_ChunkStream([b"ok-data"])),
        ]
    )

    c = ips.IpsClient("http://x", "u", "p", _sleep=sleeps.append)
    c._token = "t"
    c._http = handler_with(lambda request: next(responses))
    result = c.request_raw("GET", "/core/api/files/1")
    assert result.body == b"ok-data"
    assert result.size_bytes == 7
    assert result.sha256 == hashlib.sha256(b"ok-data").hexdigest()
    assert sleeps == [1.0, 1.0]


def test_mutation_raw_never_retries_on_429_500_401_or_timeout():
    def check(response):
        calls = []
        sleeps = []

        def handler(request):
            calls.append(request.url.path)
            return response

        c = ips.IpsClient("http://x", "u", "p", _sleep=sleeps.append)
        c._token = "t"
        c._http = handler_with(handler)
        try:
            c.mutation_raw("POST", "/core/api/objects", json={})
        except ips.IpsError:
            pass
        else:
            raise AssertionError("ожидали IpsError")
        assert len(calls) == 1, calls
        assert sleeps == [], sleeps

    check(httpx.Response(429, headers={"retry-after": "1"}))
    check(httpx.Response(500))
    check(httpx.Response(401))

    calls = []
    sleeps = []

    def timeout_handler(request):
        calls.append(request.url.path)
        raise httpx.ReadTimeout("boom", request=request)

    c = ips.IpsClient("http://x", "u", "p", _sleep=sleeps.append)
    c._token = "t"
    c._http = handler_with(timeout_handler)
    try:
        c.mutation_raw("POST", "/core/api/objects", json={})
    except ips.IpsError:
        pass
    else:
        raise AssertionError("ожидали IpsError")
    assert len(calls) == 1, calls
    assert sleeps == [], sleeps


def test_request_raw_in_memory_enforces_max_bytes():
    def handler(request):
        return httpx.Response(200, stream=_ChunkStream([b"a" * 4, b"b" * 4]))

    c = ips.IpsClient("http://x", "u", "p")
    c._token = "t"
    c._http = handler_with(handler)
    result = c.request_raw("GET", "/core/api/files/1", max_bytes=100)
    assert result.body == b"aaaabbbb"
    assert result.saved_path is None
    assert result.size_bytes == 8

    def big_handler(request):
        return httpx.Response(200, stream=_ChunkStream([b"x" * 60, b"y" * 60]))

    c._http = handler_with(big_handler)
    try:
        c.request_raw("GET", "/core/api/files/1", max_bytes=100)
    except ips.IpsError as e:
        assert e.status == 413
    else:
        raise AssertionError("ожидали IpsError 413")


def _no_bytes(obj):
    if isinstance(obj, bytes):
        return False
    if isinstance(obj, dict):
        return all(_no_bytes(v) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return all(_no_bytes(v) for v in obj)
    return True


def test_request_raw_debug_hook_never_receives_raw_bytes(tmp_path):
    from ips_mcp.debug import DebugLog

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    def handler(request):
        return httpx.Response(
            200,
            headers={"Content-Type": "image/png"},
            stream=_ChunkStream([png[:16], png[16:]]),
        )

    c = ips.IpsClient("http://x", "u", "p")
    c._token = "t"
    c._http = handler_with(handler)
    debug = DebugLog(tmp_path, c)
    c.debug_hook = debug.record_http
    save_path = tmp_path / "out.png"
    result = c.request_raw("GET", "/core/api/files/1", save_path=save_path)

    assert result.saved_path == str(save_path)
    assert len(debug.http) == 1
    entry = debug.http[0]
    assert entry["status_code"] == 200
    summary = entry["response"]
    assert summary["binary"] is True
    assert summary["content_type"] == "image/png"
    assert summary["sha256"] == hashlib.sha256(png).hexdigest()
    assert summary["size_bytes"] == len(png)
    assert summary["saved_path"] == str(save_path)
    assert _no_bytes(debug.http)
    assert json.dumps(debug.http, ensure_ascii=False) is not None


def test_content_disposition_filename_rfc5987_percent_decoding():
    assert ips._content_disposition_filename('attachment; filename="doc.bin"') == "doc.bin"
    assert ips._content_disposition_filename("attachment; filename=plain.txt") == "plain.txt"
    assert ips._content_disposition_filename("attachment; filename*=UTF-8''caf%C3%A9.bin") == "café.bin"
    assert ips._content_disposition_filename(None) is None


def test_request_raw_401_single_reauth_then_retry():
    # refresh-токен есть: 401 -> _refresh_tokens -> повтор с новым токеном
    calls = []

    def refresh_handler(request):
        calls.append(request.url.path)
        if request.url.path == "/core/api/Auth/refreshTokens":
            return httpx.Response(200, json={"accessToken": "t2", "refreshToken": "r2"})
        if len([p for p in calls if p == "/core/api/files/1"]) == 1:
            return httpx.Response(401)
        return httpx.Response(200, stream=_ChunkStream([b"data"]))

    c = ips.IpsClient("http://x", "u", "p")
    c._token = "old"
    c._refresh = "refresh-old"
    c._http = handler_with(refresh_handler)
    result = c.request_raw("GET", "/core/api/files/1")
    assert result.body == b"data"
    assert c._token == "t2"
    assert calls == ["/core/api/files/1", "/core/api/Auth/refreshTokens", "/core/api/files/1"], calls

    # без refresh-токена: 401 -> _authenticate -> повтор
    auth_calls = []

    def auth_handler(request):
        auth_calls.append(request.url.path)
        if request.url.path == "/core/api/Auth/authenticate":
            return httpx.Response(200, json={"accessToken": "t3", "refreshToken": "r3"})
        if len([p for p in auth_calls if p == "/core/api/files/1"]) == 1:
            return httpx.Response(401)
        return httpx.Response(200, stream=_ChunkStream([b"more"]))

    c2 = ips.IpsClient("http://x", "u", "p")
    c2._token = "old"
    c2._refresh = None
    c2._http = handler_with(auth_handler)
    result2 = c2.request_raw("GET", "/core/api/files/1")
    assert result2.body == b"more"
    assert c2._token == "t3"
    assert auth_calls == ["/core/api/files/1", "/core/api/Auth/authenticate", "/core/api/files/1"], auth_calls


def test_raw_streaming_error_reads_body_without_response_not_read():
    calls = []

    def err_handler(request):
        calls.append(request.url.path)
        return httpx.Response(404, stream=_ChunkStream([b"object ", b"not found"]))

    c = ips.IpsClient("http://x", "u", "p")
    c._token = "t"
    c._http = handler_with(err_handler)
    try:
        c.request_raw("GET", "/core/api/objects/999")
    except ips.IpsError as e:
        assert e.status == 404
        assert "object not found" in e.detail
    else:
        raise AssertionError("ожидали IpsError 404")
    assert calls == ["/core/api/objects/999"]

    try:
        c.mutation_raw("POST", "/core/api/objects/999", json={})
    except ips.IpsError as e:
        assert e.status == 404
        assert "object not found" in e.detail
    else:
        raise AssertionError("ожидали IpsError 404")
    assert len(calls) == 2
