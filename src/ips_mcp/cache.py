"""Ленивый SQLite-кэш имён метаданных IPS.

Наполняется одним GET на промах через IPS Web API, хранится в SQLite
(рядом с config.json или в :memory:), ключ — (base_url, kind, item_id), TTL 24 ч.
"""

import sqlite3
import sys
import threading
import time

from .ips import IpsError

CACHE_KINDS = ("object_types", "attribute_types", "relation_types", "lifecycle_steps")

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS metadata_cache ("
    "base_url TEXT NOT NULL, kind TEXT NOT NULL, item_id INTEGER NOT NULL, "
    "name TEXT NOT NULL, fetched_at REAL NOT NULL, "
    "PRIMARY KEY (base_url, kind, item_id))"
)

_NEGATIVE_TTL = 300.0

# kind -> (шаблон пути, извлечение имени из entity)
_ENDPOINTS = {
    "object_types": (
        "/core/api/metadata/objectTypes/{id}",
        lambda entity: entity.get("objectTypeName") or entity.get("objectName"),
    ),
    "attribute_types": ("/core/api/metadata/attributeTypes/{id}", lambda entity: entity.get("name")),
    "relation_types": (
        "/core/api/metadata/relationTypes/{id}",
        lambda entity: entity.get("description") or entity.get("typeName"),
    ),
    "lifecycle_steps": ("/core/api/metadata/lifeCycleSteps/{id}", lambda entity: entity.get("name")),
}


class MetadataCache:
    def __init__(self, client, db_path: str = ":memory:", ttl_hours: float = 24.0, _now=time.time):
        self._client = client
        self._db_path: str = db_path
        self._ttl: float = ttl_hours * 3600.0
        self._now = _now
        self._lock: threading.Lock = threading.Lock()
        self._negative: dict[tuple[str, int], float] = {}
        self._base_url: str = client.base_url.rstrip("/")
        self._conn: sqlite3.Connection | None = None
        self._open()

    def _open(self) -> None:
        try:
            self._conn = self._connect(self._db_path)
        except (sqlite3.Error, OSError) as error:
            sys.stderr.write(
                f"IPS-MCP: предупреждение: кэш метаданных {self._db_path!r} недоступен "
                f"({error}); использую in-memory кэш\n"
            )
            try:
                self._conn = self._connect(":memory:")
            except sqlite3.Error:
                self._conn = None

    def _connect(self, path: str) -> sqlite3.Connection:
        conn = sqlite3.connect(path, timeout=5.0, check_same_thread=False)
        if path != ":memory:":
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(_SCHEMA)
        conn.commit()
        return conn

    def get_name(self, kind: str, item_id: int | None) -> str | None:
        if item_id is None or kind not in _ENDPOINTS or self._ttl <= 0:
            return None
        now = self._now()
        key = (kind, item_id)
        with self._lock:
            expires = self._negative.get(key)
            if expires is not None and now < expires:
                return None
            if self._conn is not None:
                row = self._conn.execute(
                    "SELECT name, fetched_at FROM metadata_cache WHERE base_url=? AND kind=? AND item_id=?",
                    (self._base_url, kind, item_id),
                ).fetchone()
                if row is not None and now - row[1] < self._ttl:
                    return row[0]
            name = self._fetch(kind, item_id)
            if name is None:
                self._negative[key] = now + _NEGATIVE_TTL
                return None
            self._store(kind, item_id, name, now)
            return name

    def _fetch(self, kind: str, item_id: int) -> str | None:
        path_tpl, extract = _ENDPOINTS[kind]
        try:
            data = self._client.request("GET", path_tpl.format(id=item_id), _internal=True)
        except (IpsError, ValueError, TypeError):
            return None
        entity = data.get("entity") if isinstance(data, dict) else None
        if not isinstance(entity, dict):
            return None
        name = extract(entity)
        return name if isinstance(name, str) else None

    def _store(self, kind: str, item_id: int, name: str, now: float) -> None:
        if self._conn is None:
            return
        try:
            self._conn.execute(
                "INSERT OR REPLACE INTO metadata_cache (base_url, kind, item_id, name, fetched_at) VALUES (?,?,?,?,?)",
                (self._base_url, kind, item_id, name, now),
            )
            self._conn.commit()
        except sqlite3.Error as error:
            sys.stderr.write(f"IPS-MCP: предупреждение: запись в кэш не удалась ({error})\n")

    def clear(self, kind: str = "all") -> int:
        with self._lock:
            if kind == "all":
                self._negative.clear()
            else:
                self._negative = {k: v for k, v in self._negative.items() if k[0] != kind}
            return self._delete(kind if kind != "all" else None)

    def _delete(self, kind: str | None) -> int:
        if self._conn is None:
            return 0
        try:
            if kind is None:
                cur = self._conn.execute("DELETE FROM metadata_cache WHERE base_url=?", (self._base_url,))
            else:
                cur = self._conn.execute(
                    "DELETE FROM metadata_cache WHERE base_url=? AND kind=?", (self._base_url, kind)
                )
            self._conn.commit()
            return cur.rowcount
        except sqlite3.Error as error:
            sys.stderr.write(f"IPS-MCP: предупреждение: очистка кэша не удалась ({error})\n")
            return 0

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


def clear_cache_db(db_path: str, base_url: str | None = None, kind: str = "all", *, all_base_urls: bool = False) -> int:
    if not all_base_urls and not base_url:
        raise ValueError("clear_cache_db: укажите base_url или all_base_urls=True")
    try:
        conn = sqlite3.connect(db_path, timeout=5.0)
    except (sqlite3.Error, OSError) as error:
        sys.stderr.write(f"IPS-MCP: предупреждение: не удалось открыть кэш {db_path!r} ({error})\n")
        return 0
    try:
        conn.execute(_SCHEMA)
        if all_base_urls:
            if kind == "all":
                cur = conn.execute("DELETE FROM metadata_cache")
            else:
                cur = conn.execute("DELETE FROM metadata_cache WHERE kind=?", (kind,))
        else:
            assert base_url is not None  # guard выше: base_url обязателен без all_base_urls
            normalized = base_url.rstrip("/")
            if kind == "all":
                cur = conn.execute("DELETE FROM metadata_cache WHERE base_url=?", (normalized,))
            else:
                cur = conn.execute("DELETE FROM metadata_cache WHERE base_url=? AND kind=?", (normalized, kind))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()
