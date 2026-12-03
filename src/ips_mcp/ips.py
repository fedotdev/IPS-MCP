"""HTTP-клиент к IPS Web API + нормализация ответов."""

import datetime
import email.utils
import hashlib
import logging
import os
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any

import httpx

log = logging.getLogger("ips")

ERROR_TEXTS = {
    401: "IPS: требуется повторная аутентификация",
    403: "IPS: у сервисного аккаунта нет прав на объект",
    404: "IPS: объект не найден",
    409: "IPS: объект заблокирован другим пользователем",
    429: "IPS: превышен лимит запросов, повторите позже",
    500: "IPS: внутренняя ошибка сервера, повторите позже",
}


def _parse_retry_after(header_value: str | None) -> float | None:
    """Парсит Retry-After: целые/дробные секунды или HTTP-дату, клампит в [0, 30]."""
    if not header_value:
        return None
    value = header_value.strip()
    try:
        return max(0.0, min(float(value), 30.0))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    return max(0.0, min((when - datetime.datetime.now(when.tzinfo)).total_seconds(), 30.0))


@dataclass
class RawResponse:
    status_code: int
    content_type: str
    body: bytes
    filename_hint: str | None = None
    sha256: str = ""
    saved_path: str | None = None
    size_bytes: int = 0


class _RawDebugResponse:
    """Лёгкая заглушка ответа для debug_hook: только метаданные, без сырых байтов."""

    def __init__(self, status_code, summary):
        self.status_code = status_code
        self._summary = summary

    def json(self):
        return self._summary


def _read_error_snippet(resp, limit=2048):
    """Читает не более limit байт тела ошибки со стрима (без ResponseNotRead и OOM)."""
    buf = bytearray()
    for chunk in resp.iter_bytes():
        buf += chunk
        if len(buf) >= limit:
            break
    return bytes(buf[:limit]).decode("utf-8", "replace")[:500]


def _content_disposition_filename(header):
    """filename из Content-Disposition: filename="...", filename=... или filename*=UTF-8''..."""
    if not header:
        return None
    for part in header.split(";"):
        part = part.strip()
        if part.startswith("filename*="):
            value = part.split("=", 1)[1].strip().strip('"')
            # RFC 5987: charset''value — берём значение после '' и percent-декодим
            if "''" in value:
                value = value.split("''", 1)[1]
            return urllib.parse.unquote(value) or None
    for part in header.split(";"):
        part = part.strip()
        if part.startswith("filename="):
            return part.split("=", 1)[1].strip().strip('"') or None
    return None


class IpsError(Exception):
    def __init__(self, status, detail, path):
        self.status = status
        self.detail = detail
        self.path = path
        msg = ERROR_TEXTS.get(status, f"IPS: ошибка HTTP {status}")
        segments = [s for s in path.split("/") if s.lstrip("-").isdigit()]
        if segments:
            msg += f" (id={segments[-1]})"
        super().__init__(msg)


class IpsClient:
    def __init__(
        self,
        base_url,
        login,
        password,
        role_id=0,
        access_level_id=0,
        connect_timeout=10.0,
        read_timeout=30.0,
        _sleep=time.sleep,
    ):
        self._base = base_url.rstrip("/")
        self._login = login
        self._password = password
        self._role_id = role_id
        self._access_level_id = access_level_id
        self._http = httpx.Client(
            timeout=httpx.Timeout(connect=connect_timeout, read=read_timeout, write=read_timeout, pool=connect_timeout)
        )
        self._lock = threading.Lock()
        self._token = None
        self._refresh = None
        self.version = None  # заголовок ips-version с любого ответа сервера
        self.debug_hook = None
        self._sleep = _sleep

    @property
    def base_url(self):
        return self._base

    def _capture_version(self, resp):
        if self.version is None:
            v = resp.headers.get("ips-version")
            if v:
                self.version = v

    def request(self, method, path, **kw):
        with self._lock:
            return self._request_locked(method, path, **kw)

    def _debug_request(self, method, path, kwargs, **result):
        if self.debug_hook is not None:
            try:
                self.debug_hook(method, path, kwargs, **result)
            except Exception as error:
                log.warning("IPS-MCP DEBUG: HTTP-вызов не записан (%s)", type(error).__name__)

    def _request_locked(self, method, path, **kw):
        retry = kw.pop("_retry", True)
        no_auth_retry = kw.pop("_no_auth_retry", False)
        internal = kw.pop("_internal", False)
        max_attempts = 3 if retry else 1
        backoff = (0.5, 1.0)
        auth_retried = False
        attempt = 0
        base_headers = dict(kw.pop("headers", {}))
        while attempt < max_attempts:
            headers = dict(base_headers)
            if self._token:
                headers["Authorization"] = "Bearer " + self._token
            try:
                resp = self._http.request(method, self._base + path, headers=headers, **kw)
            except httpx.TimeoutException as e:
                if not internal:
                    self._debug_request(method, path, kw, error=e)
                if attempt < max_attempts - 1:
                    self._sleep(backoff[attempt])
                    attempt += 1
                    continue
                raise IpsError(0, f"таймаут запроса к IPS ({type(e).__name__})", path) from None
            except httpx.HTTPError as e:
                if not internal:
                    self._debug_request(method, path, kw, error=e)
                if attempt < max_attempts - 1:
                    self._sleep(backoff[attempt])
                    attempt += 1
                    continue
                raise IpsError(0, f"сетевая ошибка: {type(e).__name__}", path) from None
            self._capture_version(resp)
            if not internal:
                self._debug_request(method, path, kw, response=resp)
            if resp.status_code == 401 and not no_auth_retry and not auth_retried:
                auth_retried = True
                if self._refresh:
                    try:
                        self._refresh_tokens()
                    except IpsError:
                        # refresh-токен истёк/невалиден — входим заново по логину/паролю
                        self._refresh = None
                        self._authenticate()
                else:
                    self._authenticate()
                continue
            if resp.status_code == 429 and attempt < max_attempts - 1:
                delay = _parse_retry_after(resp.headers.get("retry-after"))
                self._sleep(delay if delay is not None else backoff[attempt])
                attempt += 1
                continue
            if resp.status_code >= 500 and attempt < max_attempts - 1:
                self._sleep(backoff[attempt])
                attempt += 1
                continue
            if resp.status_code >= 400:
                raise IpsError(resp.status_code, resp.text[:500], path)
            try:
                return resp.json()
            except ValueError:
                raise IpsError(502, "некорректный JSON от IPS", path) from None
        raise IpsError(0, "запрос не удался после повторов", path)

    def mutation(self, method, path, **kw):
        """Authenticate first, then make exactly one mutation request."""
        with self._lock:
            if not self._token:
                self._authenticate()
            return self._request_locked(method, path, _retry=False, _no_auth_retry=True, **kw)

    def request_raw(
        self,
        method: str,
        path: str,
        *,
        max_bytes: int = 50 * 1024 * 1024,
        save_path: str | os.PathLike[str] | None = None,
        **kw: Any,
    ) -> RawResponse:
        with self._lock:
            return self._request_raw_locked(method, path, max_bytes=max_bytes, save_path=save_path, **kw)

    def mutation_raw(
        self,
        method: str,
        path: str,
        *,
        max_bytes: int = 50 * 1024 * 1024,
        save_path: str | os.PathLike[str] | None = None,
        **kw: Any,
    ) -> RawResponse:
        """Authenticate first, then make exactly one raw mutation request (NEVER retries)."""
        with self._lock:
            if not self._token:
                self._authenticate()
            return self._request_raw_locked(
                method, path, _retry=False, _no_auth_retry=True, max_bytes=max_bytes, save_path=save_path, **kw
            )

    def _request_raw_locked(self, method, path, *, max_bytes, save_path, **kw):
        retry = kw.pop("_retry", True)
        no_auth_retry = kw.pop("_no_auth_retry", False)
        internal = kw.pop("_internal", False)
        max_attempts = 3 if retry else 1
        backoff = (0.5, 1.0)
        auth_retried = False
        attempt = 0
        base_headers = dict(kw.pop("headers", {}))
        save_path_str = os.fspath(save_path) if save_path is not None else None
        tmp_path = save_path_str + ".tmp" if save_path_str is not None else None
        while attempt < max_attempts:
            headers = dict(base_headers)
            if self._token:
                headers["Authorization"] = "Bearer " + self._token
            need_auth = False
            try:
                with self._http.stream(method, self._base + path, headers=headers, **kw) as resp:
                    self._capture_version(resp)
                    if resp.status_code == 401 and not no_auth_retry and not auth_retried:
                        need_auth = True
                    elif resp.status_code == 429 and attempt < max_attempts - 1:
                        delay = _parse_retry_after(resp.headers.get("retry-after"))
                        self._sleep(delay if delay is not None else backoff[attempt])
                        attempt += 1
                    elif resp.status_code >= 500 and attempt < max_attempts - 1:
                        self._sleep(backoff[attempt])
                        attempt += 1
                    elif resp.status_code >= 400:
                        raise IpsError(resp.status_code, _read_error_snippet(resp), path)
                    else:
                        result = self._consume_stream(resp, path, max_bytes, save_path_str, tmp_path)
                        if not internal:
                            self._debug_request(
                                method,
                                path,
                                kw,
                                response=_RawDebugResponse(
                                    result.status_code,
                                    {
                                        "binary": True,
                                        "content_type": result.content_type,
                                        "size_bytes": result.size_bytes,
                                        "sha256": result.sha256,
                                        "saved_path": result.saved_path,
                                    },
                                ),
                            )
                        return result
            except httpx.TimeoutException as e:
                self._cleanup_tmp(tmp_path)
                if not internal:
                    self._debug_request(method, path, kw, error=e)
                if attempt < max_attempts - 1:
                    self._sleep(backoff[attempt])
                    attempt += 1
                    continue
                raise IpsError(0, f"таймаут запроса к IPS ({type(e).__name__})", path) from None
            except httpx.HTTPError as e:
                self._cleanup_tmp(tmp_path)
                if not internal:
                    self._debug_request(method, path, kw, error=e)
                if attempt < max_attempts - 1:
                    self._sleep(backoff[attempt])
                    attempt += 1
                    continue
                raise IpsError(0, f"сетевая ошибка: {type(e).__name__}", path) from None
            if need_auth:
                # Стрим закрыт: повторно аутентифицируемся вне with-блока, затем повторяем запрос.
                auth_retried = True
                if self._refresh:
                    try:
                        self._refresh_tokens()
                    except IpsError:
                        # refresh-токен истёк/невалиден — входим заново по логину/паролю
                        self._refresh = None
                        self._authenticate()
                else:
                    self._authenticate()
        raise IpsError(0, "запрос не удался после повторов", path)

    @staticmethod
    def _cleanup_tmp(tmp_path):
        if tmp_path is not None:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    @staticmethod
    def _consume_stream(resp, path, max_bytes, save_path, tmp_path):
        """Стримит 2xx-тело в память или в `<save_path>.tmp`, затем атомарно os.replace."""
        content_type = resp.headers.get("content-type", "")
        filename_hint = _content_disposition_filename(resp.headers.get("content-disposition"))
        sha = hashlib.sha256()
        size = 0
        try:
            if save_path is not None:
                parent = os.path.dirname(save_path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with open(tmp_path, "wb") as stream:
                    for chunk in resp.iter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise IpsError(413, f"ответ превышает лимит {max_bytes} байт", path)
                        sha.update(chunk)
                        stream.write(chunk)
                os.replace(tmp_path, save_path)
                return RawResponse(
                    status_code=resp.status_code,
                    content_type=content_type,
                    body=b"",
                    filename_hint=filename_hint,
                    sha256=sha.hexdigest(),
                    saved_path=str(save_path),
                    size_bytes=size,
                )
            buf = bytearray()
            for chunk in resp.iter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    raise IpsError(413, f"ответ превышает лимит {max_bytes} байт", path)
                sha.update(chunk)
                buf += chunk
            return RawResponse(
                status_code=resp.status_code,
                content_type=content_type,
                body=bytes(buf),
                filename_hint=filename_hint,
                sha256=sha.hexdigest(),
                saved_path=None,
                size_bytes=size,
            )
        except Exception:
            if tmp_path is not None:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            raise

    def set_role(self, role_id):
        """Переключает роль и заново входит: токены привязаны к роли."""
        with self._lock:
            if role_id == self._role_id and self._token:
                return
            self._role_id = role_id
            self._token = None
            self._refresh = None
            self._authenticate()

    def _authenticate(self):
        path = "/core/api/Auth/authenticate"
        try:
            resp = self._http.post(
                self._base + path,
                json={
                    "loginName": self._login,
                    "password": self._password,
                    "passwordType": "plainText",
                    "roleID": self._role_id,
                    "accessLevelID": self._access_level_id,
                },
            )
        except httpx.TimeoutException as e:
            raise IpsError(0, f"таймаут запроса к IPS ({type(e).__name__})", path) from None
        except httpx.HTTPError as e:
            raise IpsError(0, f"сетевая ошибка: {type(e).__name__}", path) from None
        if resp.status_code >= 400:
            raise IpsError(resp.status_code, resp.text[:300], path)
        self._capture_version(resp)
        try:
            d = resp.json()
        except ValueError:
            raise IpsError(502, "некорректный JSON от IPS", path) from None
        if not isinstance(d, dict) or "accessToken" not in d or "refreshToken" not in d:
            raise IpsError(502, "IPS не вернул accessToken/refreshToken", path)
        self._token = d["accessToken"]
        self._refresh = d["refreshToken"]

    def _refresh_tokens(self):
        path = "/core/api/Auth/refreshTokens"
        try:
            resp = self._http.post(
                self._base + path,
                json={
                    "accessToken": self._token,
                    "refreshToken": self._refresh,
                },
            )
        except httpx.TimeoutException as e:
            raise IpsError(0, f"таймаут запроса к IPS ({type(e).__name__})", path) from None
        except httpx.HTTPError as e:
            raise IpsError(0, f"сетевая ошибка: {type(e).__name__}", path) from None
        if resp.status_code >= 400:
            raise IpsError(resp.status_code, resp.text[:300], path)
        try:
            d = resp.json()
        except ValueError:
            raise IpsError(502, "некорректный JSON от IPS", path) from None
        if not isinstance(d, dict) or "accessToken" not in d or "refreshToken" not in d:
            raise IpsError(502, "IPS не вернул accessToken/refreshToken", path)
        self._token = d["accessToken"]
        self._refresh = d["refreshToken"]
        log.info("token refreshed")


def _lookup_name(cache, kind, item_id):
    """Имя по ID через MetadataCache.get_name или словарь-справочник (тесты)."""
    if item_id is None:
        return None
    if hasattr(cache, "get_name"):
        return cache.get_name(kind, item_id)
    table = cache.get(kind) if isinstance(cache, dict) else None
    return table.get(item_id) if isinstance(table, dict) else None


def decorate_object(d, cache):
    d = dict(d)
    name = _lookup_name(cache, "object_types", d.get("objectType"))
    if name:
        d["objectTypeName"] = name
    step = _lookup_name(cache, "lifecycle_steps", d.get("lcStep"))
    if step:
        d["lcStepName"] = step
    return d


def decorate_relation(d, cache):
    d = dict(d)
    name = _lookup_name(cache, "relation_types", d.get("relationType"))
    if name:
        d["relationTypeName"] = name
    return d


def decorate_attrs(items, cache):
    out = []
    for it in items:
        it = dict(it)
        if not it.get("attributeName"):
            it["attributeName"] = _lookup_name(cache, "attribute_types", it.get("attributeId"))
        out.append(it)
    return out


def decorate_composition(items, cache):
    return [
        {
            "object": decorate_object(p.get("object", {}), cache),
            "relation": decorate_relation(p.get("relation", {}), cache),
        }
        for p in items
    ]


def paged(items, page=1, page_size=50):
    total = len(items)
    page_size = max(1, min(page_size or 50, 1000))
    page = max(1, page or 1)
    start = (page - 1) * page_size
    return {
        "items": items[start : start + page_size],
        "total": total,
        "page": page,
        "page_size": page_size,
        "has_more": start + page_size < total,
    }


def resolve_object_links(client, cache, attrs, cap=10):
    """Разворачивает ftObjectLink-атрибуты: числовой ID -> {id, objectType, caption}.

    Ограничение |cap| запросов к IPS за один вызов инструмента,
    чтобы не превращать чтение в веер HTTP-запросов.
    """
    out, resolved = [], 0
    for it in attrs:
        it = dict(it)
        values = it.get("values") or []
        if it.get("attributeType") == "ftObjectLink" and values and resolved < cap:
            links = []
            for v in values:
                if v is None:
                    links.append(None)
                    continue
                try:
                    obj = client.request("GET", f"/core/api/objects/{v}").get("entity") or {}
                except IpsError:
                    obj = {}
                links.append(
                    {
                        "id": v,
                        "objectType": obj.get("objectType"),
                        "objectTypeName": _lookup_name(cache, "object_types", obj.get("objectType")),
                        "caption": obj.get("caption"),
                    }
                )
                resolved += 1
                if resolved >= cap:
                    break
            it["resolvedValues"] = links
        out.append(it)
    return out


def snapshot_attr(client, object_id, attribute_id):
    """Текущее значение атрибута для preview."""
    for a in client.request("GET", f"/core/api/objects/{object_id}/attributesValues"):
        if a.get("attributeId") == attribute_id:
            return a
    return None


def write_attribute(client, object_id, attribute_id, value):
    """Выполняет checkout → edit → set attributes → saveChanges → checkIn.

    При ошибке после checkout отменяет рабочую копию через cancelChanges.
    """
    wc = None
    checked_in = False
    try:
        wc = client.mutation(
            "POST", f"/core/api/objects/{object_id}/checkOut", params={"isNeedToLogModificationHistory": True}, json={}
        ).get("result")
        if isinstance(wc, bool) or not isinstance(wc, int):
            raise IpsError(
                500, f"checkOut вернул неверный workingCopyId: {wc!r}", f"/core/api/objects/{object_id}/checkOut"
            )
        client.mutation(
            "POST", f"/core/api/objects/{wc}/edit", params={"isNeedToLogModificationHistory": True}, json={}
        )
        client.mutation(
            "POST", f"/core/api/objects/{wc}/attributes", json=[{"attributeID": attribute_id, "values": [value]}]
        )
        client.mutation(
            "POST", f"/core/api/objects/{wc}/saveChanges", params={"isNeedToLogModificationHistory": True}, json={}
        )
        version = client.mutation(
            "POST", f"/core/api/objects/{wc}/checkIn", params={"isNeedToLogModificationHistory": True}, json={}
        ).get("result")
        checked_in = True
        return {"objectId": object_id, "workingCopyId": wc, "versionId": version}
    except Exception:
        if not checked_in and isinstance(wc, int) and not isinstance(wc, bool):
            try:
                client.mutation(
                    "POST",
                    "/core/api/objects/cancelChanges",
                    params={"isNeedToLogModificationHistory": True, "isNeedToIgnoreExceptions": True},
                    json=[wc],
                )
            except Exception:
                pass  # исходная ошибка важнее; незавершённый checkout виден в аудите
        raise


def read_attr_value(client, object_id, attribute_id):
    for a in client.request("GET", f"/core/api/objects/{object_id}/attributesValues"):
        if a.get("attributeId") == attribute_id:
            return a.get("values")
    return None
