"""Read-only live smoke-тесты против реального сервера IPS.

Запускаются только явно: `pytest -m live`. Требуют config.json или env
(IPS_BASE_URL, IPS_LOGIN, IPS_PASSWORD). Ничего не пишут в IPS.
"""

import os
import sys

import pytest

sys.path.insert(0, "src")

from ips_mcp import ips
from ips_mcp.cache import MetadataCache
from ips_mcp.server import McpServer, _resolve_cache_db, default_config_path, load_config

pytestmark = pytest.mark.live


def _env(name, default=""):
    return os.environ.get(name, default)


@pytest.fixture(scope="session")
def server():
    config_path = default_config_path()
    load_config(config_path)
    base_url = _env("IPS_BASE_URL").strip()
    login = _env("IPS_LOGIN")
    password = _env("IPS_PASSWORD")
    if not (base_url and login and password):
        pytest.skip("live-тест требует IPS_BASE_URL, IPS_LOGIN и IPS_PASSWORD (config.json или env)")
    role_techno = int(_env("IPS_ROLE_TECHNO_ID") or _env("IPS_ROLE_ID", "0"))
    role_prog = int(_env("IPS_ROLE_PROG_ID") or role_techno)
    client = ips.IpsClient(base_url, login, password, role_id=role_techno)
    cache = MetadataCache(client, db_path=_resolve_cache_db(config_path))
    return McpServer(client, cache, roles={"techno": role_techno, "prog": role_prog})


def test_live_current_user(server):
    result = server._by_name["ips_get_current_user"]["call"]({})
    assert isinstance(result, dict)


def test_live_server_version(server):
    result = server._by_name["ips_get_server_version"]["call"]({})
    assert isinstance(result, dict)
    assert "baseUrl" in result


def test_live_lifecycle(server):
    result = server._by_name["ips_get_lifecycle"]["call"]({})
    assert isinstance(result, list)


def test_live_object_and_attributes(server):
    raw = _env("IPS_LIVE_OBJECT_ID")
    if not raw:
        pytest.skip("IPS_LIVE_OBJECT_ID не задан — пропускаю проверку объекта")
    object_id = int(raw)
    obj = server._by_name["ips_get_object"]["call"]({"object_id": object_id})
    assert isinstance(obj, dict)
    assert obj.get("objectTypeName"), "MetadataCache должен подставить objectTypeName"
    attrs = server._by_name["ips_get_object_attributes"]["call"]({"object_id": object_id})
    assert "items" in attrs and "total" in attrs
