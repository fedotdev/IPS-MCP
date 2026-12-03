# Changelog

Все значимые изменения проекта IPS-MCP документируются здесь.

Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/),
проект придерживается [Semantic Versioning](https://semver.org/lang/ru/).

## [0.3.0] — 2026-12-03

### Added

- Мета-диспетчер Web API: `ips_api_search`, `ips_api_describe`, `ips_api_call`
  (read, регистрируются всегда) и `ips_api_prepare` / `ips_api_commit`
  (write, только при `IPS_ENABLE_WRITE=true`) поверх предсобранного каталога
  `src/ips_mcp/api_catalog.json` — все 744 операции IPS Web API.
- Безопасное скачивание бинарных/файловых ответов через `save_to` в
  `IPS_DOWNLOAD_DIR` (по умолчанию `downloads`, относительный путь — от каталога
  `config.json`) с защитой от path traversal, стримингом с лимитом
  `IPS_MAX_DOWNLOAD_MB` (по умолчанию `50`, диапазон `1..500`), отказом от
  перезаписи без `overwrite=true` и атомарной записью (`.tmp` → `replace`).
- Стриминг-методы `IpsClient.request_raw` / `mutation_raw` для сырых/бинарных
  ответов с повторными попытками только на read и без повторов на mutation.
- Классификация операций каталога `access`: `read` / `write` / `blocked`;
  endpoint'ы `Auth`/`Sso` и `multipart/form-data` загрузки всегда `blocked`.

### Changed

- `server.py` регистрирует read-инструменты диспетчера безусловно, write — только
  при `IPS_ENABLE_WRITE`; `McpServer.handle` учитывает `ips_api_commit` наряду с
  `ips_commit_*` при фиксации статуса.
- `debug.py` помечает `ips_api_prepare` как `preview` наряду с `ips_prepare_*`;
  бинарные ответы в DEBUG-журнал не дампятся (только `saved_path`, `size_bytes`,
  `content_type`, `sha256`).
- `pyproject.toml` включает `api_catalog.json` в `[tool.setuptools.package-data]`.

## [0.2.0] — 2026-12-02

### Added

- Ленивый SQLite-кэш имён метаданных `MetadataCache` (`src/ips_mcp/cache.py`) вместо
  ручной выгрузки `gloss.db`: имена типов/атрибутов/связей/шагов ЖЦ подставляются
  запросом к IPS Web API по промаху. Ключ — `base_url`, TTL 24 ч.
- Конфиг `IPS_CACHE_DB` (путь к кэшу; `""` = in-memory) и `IPS_CACHE_TTL_HOURS`
  (`0` полностью отключает автообогащение).
- Read-only инструмент `ips_clear_metadata_cache` и CLI `ips-mcp clear-cache`
  для ручного сброса кэша без запуска MCP-клиента.
- Обработка `429 Too Many Requests` для read-запросов: `Retry-After` + экспоненциальный
  backoff (0.5s, 1.0s), верхний порог 30s. Явные таймауты connect/read/write/pool.
- Единый формат ошибок без стек-трейсов; `_authenticate()` больше не пробрасывает
  сырые исключения `httpx` и не утекает пароль/токен в текст ошибки.
- `ruff`, `mypy`, `pytest` с конфигурацией в `pyproject.toml`, `.pre-commit-config.yaml`
  и GitHub Actions CI (Python 3.10 и 3.13).
- `.env.example` со всеми актуальными ключами окружения.
- Read-only live smoke-тесты `tests/test_live.py` (`pytest -m live`).
- Единый стандарт MCP-схем: `additionalProperties: false` на каждом инструменте,
  явные `minimum`/`maximum` на ограниченных числовых параметрах, стандартизованные
  русские `description`. `serverInfo.version` берётся из метаданных пакета.

### Changed

- `serverInfo.version` в `initialize` и версия пакета в `pyproject.toml` используют единый источник `ips_mcp.__version__`.
- `ips_get_composition_tree` валидирует `max_depth` (1..20, default 3) и `max_nodes`
  (1..5000, default 500), отклоняя булевы и значения вне границ (`IpsError 400`).
- `object_id` и `project_version_id` остаются без `minimum: 0` — рабочие копии IPS
  имеют отрицательные ID.
- `README.md` и `docs/IPS-MCP-CONTRACT.md` синхронизированы с реальным `tools/list`.

### Removed

- Инструменты удаления `ips_prepare_delete_object` / `ips_commit_delete_object`
  (delete-операции через мост недоступны).
- `gloss.db`, `gloss/generate_gloss.py` и параметр `IPS_GLOSS_DB`.
- Неиспользуемый путь создания по прототипу как отдельный инструмент
  (`ips_prepare_create_by_prototype`); создание по прототипу осталось в
  `ips_prepare_create_object` / `ips_commit_create_object`.
- Внутренние IP-адреса, ID ролей, ID/GUID объектов и личные локальные пути из
  отслеживаемых файлов.

## [0.1.0] — 2026-02-01

### Added

- Read-only MCP-сервер на stdlib (JSON-RPC 2.0 поверх stdio) без MCP SDK.
- Read-only инструменты: объекты, атрибуты, состав, связи, метаданные, жизненный
  цикл, безопасный поиск, дерево состава.
- Двухфазная запись (`ips_prepare_* → ips_commit_*`) с одноразовым `request_id`.
- JWT-авторизация с lazy-входом и refresh после `401`.
- DEBUG MODE (`IPS_DEBUG_MODE`) с локальными журналами и кейсами.
- База знаний `gloss.db` для подстановки имён типов/атрибутов/связей.
