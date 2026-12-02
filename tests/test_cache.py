import io
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import redirect_stderr
from unittest.mock import patch

sys.path.insert(0, "src")

from ips_mcp import cache, ips
from ips_mcp.server import McpServer, clear_cache_cli


class FakeClient:
    def __init__(self, base_url="http://x", responses=None):
        self.base_url = base_url
        self.calls = []
        self.responses = responses or {}

    def request(self, method, path, **kw):
        self.calls.append((method, path, kw))
        return self.responses.get(path, {})


class ErrorClient:
    base_url = "http://x"

    def __init__(self):
        self.calls = 0

    def request(self, method, path, **kw):
        self.calls += 1
        raise ips.IpsError(403, "нет прав", path)


def test_lazy_fetch_and_sqlite_persistence():
    responses = {
        "/core/api/metadata/objectTypes/10": {"entity": {"objectTypeName": "Операция"}},
        "/core/api/metadata/attributeTypes/20": {"entity": {"name": "Номер объекта"}},
        "/core/api/metadata/relationTypes/30": {"entity": {"description": "Технологический состав"}},
        "/core/api/metadata/lifeCycleSteps/40": {"entity": {"name": "Разработка"}},
    }
    client = FakeClient(responses=responses)
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "cache.db")
        c = cache.MetadataCache(client, db_path=db)
        assert c.get_name("object_types", 10) == "Операция"
        assert c.get_name("attribute_types", 20) == "Номер объекта"
        assert c.get_name("relation_types", 30) == "Технологический состав"
        assert c.get_name("lifecycle_steps", 40) == "Разработка"
        assert len(client.calls) == 4
        assert all(kw.get("_internal") is True for _, _, kw in client.calls)
        # второй вызов — без HTTP
        assert c.get_name("object_types", 10) == "Операция"
        assert len(client.calls) == 4
        # свежий экземпляр на том же файле — без HTTP
        client2 = FakeClient(responses=responses)
        c2 = cache.MetadataCache(client2, db_path=db)
        assert c2.get_name("object_types", 10) == "Операция"
        assert len(client2.calls) == 0
        c.close()
        c2.close()


def test_endpoint_field_fallbacks():
    responses = {
        "/core/api/metadata/objectTypes/1": {"entity": {"objectName": "Деталь"}},
        "/core/api/metadata/relationTypes/2": {"entity": {"typeName": "Состав"}},
    }
    client = FakeClient(responses=responses)
    c = cache.MetadataCache(client, db_path=":memory:")
    assert c.get_name("object_types", 1) == "Деталь"
    assert c.get_name("relation_types", 2) == "Состав"
    c.close()


def test_base_url_isolation_and_normalization():
    responses = {"/core/api/metadata/objectTypes/1": {"entity": {"objectTypeName": "Деталь"}}}
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "cache.db")
        ca = cache.MetadataCache(FakeClient("http://a:8080/", responses), db_path=db)
        assert ca.get_name("object_types", 1) == "Деталь"
        # тот же base_url без слеша попадает в сохранённую запись
        a2 = FakeClient("http://a:8080", responses)
        ca2 = cache.MetadataCache(a2, db_path=db)
        assert ca2.get_name("object_types", 1) == "Деталь"
        assert len(a2.calls) == 0
        # другой base_url изолирован
        b = FakeClient("http://b:8080", responses)
        cb = cache.MetadataCache(b, db_path=db)
        assert cb.get_name("object_types", 1) == "Деталь"
        assert len(b.calls) == 1
        ca.close()
        ca2.close()
        cb.close()


def test_ttl_expiration_refetches():
    class Clock:
        def __init__(self):
            self.t = 0.0

        def __call__(self):
            return self.t

    clock = Clock()
    responses = {"/core/api/metadata/objectTypes/1": {"entity": {"objectTypeName": "Деталь"}}}
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "cache.db")
        client = FakeClient(responses=responses)
        c = cache.MetadataCache(client, db_path=db, ttl_hours=24.0, _now=clock)
        assert c.get_name("object_types", 1) == "Деталь"
        assert len(client.calls) == 1
        # в пределах TTL — без HTTP
        assert c.get_name("object_types", 1) == "Деталь"
        assert len(client.calls) == 1
        # за пределами TTL — повторный GET и обновление SQLite
        clock.t = 25 * 3600
        assert c.get_name("object_types", 1) == "Деталь"
        assert len(client.calls) == 2
        client2 = FakeClient(responses=responses)
        c2 = cache.MetadataCache(client2, db_path=db, ttl_hours=24.0, _now=clock)
        assert c2.get_name("object_types", 1) == "Деталь"
        assert len(client2.calls) == 0
        c.close()
        c2.close()


def test_ttl_zero_disables_enrichment():
    responses = {"/core/api/metadata/objectTypes/1": {"entity": {"objectTypeName": "Деталь"}}}
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "cache.db")
        client = FakeClient(responses=responses)
        c = cache.MetadataCache(client, db_path=db, ttl_hours=0)
        assert c.get_name("object_types", 1) is None
        assert len(client.calls) == 0
        c.close()
        conn = sqlite3.connect(db)
        assert conn.execute("SELECT COUNT(*) FROM metadata_cache").fetchone()[0] == 0
        conn.close()


def test_api_error_graceful_degradation_and_negative_cache():
    client = ErrorClient()
    c = cache.MetadataCache(client, db_path=":memory:")
    assert c.get_name("object_types", 1) is None
    assert client.calls == 1
    # negative cache: повтор в течение 5 мин без HTTP
    assert c.get_name("object_types", 1) is None
    assert client.calls == 1
    # clear сбрасывает negative cache — повторный запрос
    c.clear()
    assert c.get_name("object_types", 1) is None
    assert client.calls == 2
    c.close()


def test_unwritable_db_path_degrades_to_memory():
    responses = {"/core/api/metadata/objectTypes/1": {"entity": {"objectTypeName": "Деталь"}}}
    with tempfile.TemporaryDirectory() as tmp:
        stderr = io.StringIO()
        client = FakeClient(responses=responses)
        with redirect_stderr(stderr):
            c = cache.MetadataCache(client, db_path=tmp)  # каталог, а не файл
        assert c.get_name("object_types", 1) == "Деталь"
        assert len(client.calls) == 1
        assert "in-memory" in stderr.getvalue()
        c.close()


def test_clear_cache_scoped_to_base_url_and_kind():
    responses = {
        "/core/api/metadata/objectTypes/1": {"entity": {"objectTypeName": "Деталь"}},
        "/core/api/metadata/attributeTypes/2": {"entity": {"name": "Номер"}},
    }
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "cache.db")
        made = []

        def mk(base):
            client = FakeClient(base, responses)
            c = cache.MetadataCache(client, db_path=db)
            made.append(c)
            return client, c

        _, ca1 = mk("http://a")
        assert ca1.get_name("object_types", 1) == "Деталь"
        assert ca1.get_name("attribute_types", 2) == "Номер"
        _, cb1 = mk("http://b")
        assert cb1.get_name("object_types", 1) == "Деталь"

        # clear("object_types") удаляет только этот kind для текущего base_url
        assert ca1.clear("object_types") == 1
        a_attr, ca_attr = mk("http://a")
        assert ca_attr.get_name("attribute_types", 2) == "Номер"
        assert len(a_attr.calls) == 0
        b_obj, cb_obj = mk("http://b")
        assert cb_obj.get_name("object_types", 1) == "Деталь"
        assert len(b_obj.calls) == 0
        a_obj, ca_obj = mk("http://a")
        assert ca_obj.get_name("object_types", 1) == "Деталь"
        assert len(a_obj.calls) == 1

        # clear("all") для a удаляет оставшиеся записи a, не трогая b
        assert ca1.clear("all") == 2
        b2, cb2 = mk("http://b")
        assert cb2.get_name("object_types", 1) == "Деталь"
        assert len(b2.calls) == 0

        for c in made:
            c.close()


def test_decorate_object_adds_lc_step_name():
    responses = {
        "/core/api/metadata/objectTypes/10": {"entity": {"objectTypeName": "Операция"}},
        "/core/api/metadata/lifeCycleSteps/5": {"entity": {"name": "Разработка"}},
    }
    c = cache.MetadataCache(FakeClient(responses=responses), db_path=":memory:")
    out = ips.decorate_object({"objectID": 1, "objectType": 10, "lcStep": 5}, c)
    assert out["objectTypeName"] == "Операция"
    assert out["lcStepName"] == "Разработка"
    c.close()


def test_clear_metadata_cache_tool_and_cli():
    responses = {"/core/api/metadata/objectTypes/1": {"entity": {"objectTypeName": "Деталь"}}}
    client = FakeClient(responses=responses)
    c = cache.MetadataCache(client, db_path=":memory:")
    assert c.get_name("object_types", 1) == "Деталь"
    server = McpServer(client, c)
    tool = server._by_name["ips_clear_metadata_cache"]["call"]
    assert tool({"kind": "object_types"}) == {"baseUrl": "http://x", "kind": "object_types", "cleared": 1}
    assert tool({})["kind"] == "all"
    c.close()

    with tempfile.TemporaryDirectory() as tmp:
        cfg = os.path.join(tmp, "config.json")
        db = os.path.join(tmp, "metadata_cache.db")
        with open(cfg, "w", encoding="utf-8") as fh:
            json.dump({"IPS_BASE_URL": "http://x", "IPS_CACHE_DB": "metadata_cache.db"}, fh)
        cx = cache.MetadataCache(FakeClient("http://x", responses), db_path=db)
        assert cx.get_name("object_types", 1) == "Деталь"
        co = cache.MetadataCache(FakeClient("http://other", responses), db_path=db)
        assert co.get_name("object_types", 1) == "Деталь"

        with patch.dict(os.environ, {}, clear=True), redirect_stderr(io.StringIO()):
            assert clear_cache_cli(["--config", cfg]) == 0
        conn = sqlite3.connect(db)
        rows = conn.execute("SELECT base_url, kind, item_id FROM metadata_cache").fetchall()
        conn.close()
        assert ("http://x", "object_types", 1) not in rows
        assert ("http://other", "object_types", 1) in rows

        with patch.dict(os.environ, {}, clear=True), redirect_stderr(io.StringIO()):
            assert clear_cache_cli(["--config", cfg, "--all"]) == 0
        conn = sqlite3.connect(db)
        assert conn.execute("SELECT COUNT(*) FROM metadata_cache").fetchone()[0] == 0
        conn.close()

        cx.close()
        co.close()


def test_clear_cache_cli_v01_config_without_cache_db():
    """v0.1 config без IPS_CACHE_DB: clear-cache чистит <config_dir>/metadata_cache.db, а не :memory:."""
    responses = {"/core/api/metadata/objectTypes/1": {"entity": {"objectTypeName": "Деталь"}}}
    with tempfile.TemporaryDirectory() as tmp:
        cfg = os.path.join(tmp, "config.json")
        default_db = os.path.join(tmp, "metadata_cache.db")
        with open(cfg, "w", encoding="utf-8") as fh:
            json.dump({"IPS_BASE_URL": "http://x"}, fh)  # нет IPS_CACHE_DB
        cx = cache.MetadataCache(FakeClient("http://x", responses), db_path=default_db)
        assert cx.get_name("object_types", 1) == "Деталь"
        cx.close()

        with patch.dict(os.environ, {}, clear=True), redirect_stderr(io.StringIO()):
            assert clear_cache_cli(["--config", cfg]) == 0
        conn = sqlite3.connect(default_db)
        assert conn.execute("SELECT COUNT(*) FROM metadata_cache").fetchone()[0] == 0
        conn.close()


def test_clear_cache_cli_missing_base_url_errors_without_wipe():
    """Без --all и без IPS_BASE_URL: exit code 2, таблица не трогается."""
    responses = {"/core/api/metadata/objectTypes/1": {"entity": {"objectTypeName": "Деталь"}}}
    with tempfile.TemporaryDirectory() as tmp:
        cfg = os.path.join(tmp, "config.json")
        db = os.path.join(tmp, "metadata_cache.db")
        with open(cfg, "w", encoding="utf-8") as fh:
            json.dump({"IPS_CACHE_DB": "metadata_cache.db"}, fh)  # нет IPS_BASE_URL
        made = [cache.MetadataCache(FakeClient(u, responses), db_path=db) for u in ("http://x", "http://other")]
        for c in made:
            assert c.get_name("object_types", 1) == "Деталь"
            c.close()

        stderr = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), redirect_stderr(stderr):
            assert clear_cache_cli(["--config", cfg]) == 2
        assert "IPS_BASE_URL" in stderr.getvalue()
        conn = sqlite3.connect(db)
        assert conn.execute("SELECT COUNT(*) FROM metadata_cache").fetchone()[0] == 2  # не стёрто
        conn.close()


def test_relative_cache_db_env_resolves_from_config_dir():
    """Относительный IPS_CACHE_DB из env разрешается от config_dir, а не cwd."""
    responses = {"/core/api/metadata/objectTypes/1": {"entity": {"objectTypeName": "Деталь"}}}
    with tempfile.TemporaryDirectory() as tmp:
        cfg = os.path.join(tmp, "config.json")
        with open(cfg, "w", encoding="utf-8") as fh:
            json.dump({"IPS_BASE_URL": "http://x"}, fh)
        expected = os.path.normpath(os.path.join(tmp, "cache_rel.db"))
        cx = cache.MetadataCache(FakeClient("http://x", responses), db_path=expected)
        assert cx.get_name("object_types", 1) == "Деталь"
        cx.close()

        # env задаёт относительный путь; load_config его не трогает (env выигрывает)
        with patch.dict(os.environ, {"IPS_CACHE_DB": "cache_rel.db"}, clear=True), redirect_stderr(io.StringIO()):
            assert clear_cache_cli(["--config", cfg]) == 0
        conn = sqlite3.connect(expected)
        assert conn.execute("SELECT COUNT(*) FROM metadata_cache").fetchone()[0] == 0
        conn.close()


def test_fetch_non_json_response_degrades_to_none():
    """Не-JSON 200-ответ (ValueError из resp.json) не роняет вызов инструмента."""

    class MalformedClient:
        base_url = "http://x"

        def request(self, method, path, **kw):
            raise ValueError("no JSON in 200 response")

    c = cache.MetadataCache(MalformedClient(), db_path=":memory:")
    assert c.get_name("object_types", 1) is None
    c.close()


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok: {t.__name__}")
