# Дизайн обновления IPS-MCP (v0.2.0)

**Дата:** 2026-12-02  
**Репозиторий:** `D:\IPS\IPS-MCP`  
**Выбранный подход:** Подход A — точечное обновление без пересборки пакетов + ленивый локальный SQLite-кэш метаданных.

---

## 1. Зачем делаем это обновление

`IPS-MCP` устанавливается на клиентских машинах через `ips-suite-mcp` (OpenCode, Claude Desktop, Cursor, VS Code) и используется как единственный шлюз к IPS Web API, в том числе из Code Mode рецептов Suite v6.

Текущая версия `0.1.0` имеет четыре практических ограничения:
1. В репозитории остались внутренние IP, ID ролей, захардкоженный delete allowlist и локальный путь пользователя (`C:\Users\fedor\...`), что мешает безопасно публиковать проект.
2. Имена типов/атрибутов/связей зависят от ручной выгрузки `gloss.db` из Excel; установщик `ips-suite-mcp` её не создаёт, поэтому у клиентов подстановка имён не работает.
3. HTTP-клиент не обрабатывает `429 Too Many Requests`, использует один общий таймаут и в `_authenticate()` может пробрасывать сырые исключения `httpx`.
4. Описания/схемы инструментов и документация (`README.md`, `docs/IPS-MCP-CONTRACT.md`) частично разошлись с кодом, а CI/линтеров и live smoke-тестов нет.

---

## 2. Цели, не-цели и анти-цели

### Цели
- **Этап 1 (Гигиена и безопасность):** убрать все внутренние адреса, ID, пути и delete-инструменты; синхронизировать README/контракт с кодом; добавить `.env.example`, `ruff`, `mypy`, `pytest` в `pre-commit` и GitHub Actions.
- **Этап 2 (Автокэш метаданных):** заменить `gloss.db` и `gloss/generate_gloss.py` на локальный SQLite-кэш рядом с `config.json` (наполняется лениво через IPS Web API, ключ `base_url`, TTL 24 ч, сброс кэша).
- **Этап 3 (Надёжность HTTP-клиента):** обработка `429` (`Retry-After` + экспоненциальный backoff) только для read, явные таймауты connect/read, единый формат ошибок без стек-трейсов.
- **Этап 4 (Качество MCP-слоя):** единый стандарт `description` и `inputSchema`, read-only live smoke-тесты (`pytest -m live`), `CHANGELOG.md` и SemVer (`0.2.0`).

### Не-цели
- Покрытие всех 723 методов IPS Web API через мета-диспетчер по Swagger (вынесено в отдельный следующий релиз **v0.3.0**).
- Добавление составных write-операций на сервере (по `SPEC.md` Suite v6 они запрещены без замеров).
- Пересборка структуры пакетов по образцу `aioips` (`core/`, `tools/`, `schemas/`).
- Прямой доступ к серверной СУБД IPS (кэш работает исключительно через IPS Web API).
- Добавление новых runtime-зависимостей (остаётся только `httpx` + stdlib `sqlite3`).
- Опциональный JSON/YAML-словарь бизнес-подсказок поверх кэша (отложен до появления реального сценария).

### Анти-цели
- Повторы (retry) на любых `mutation` / `ips_commit_*` запросах.
- Поломка установщика `ips-suite-mcp` (`ips-mcp init --config <path>`, `doctor --smoke`, `import ips_mcp, httpx`, read-only по умолчанию).
- Переименование или искажение идентификаторов IPS (`objectID`, `id`, `versionID`, `objectGUID`, `relationID`, отрицательный `workingCopyId`).
- Утечка паролей, токенов, внутренних IP или локальных путей в git, ответы MCP, аудит или DEBUG-журнал.

---

## 3. Ограничения

- Python 3.10+, единственная runtime-зависимость — `httpx`.
- Все относительные пути в конфиге (`IPS_CACHE_DB`, `IPS_AUDIT_LOG`, `debug/`) разрешаются относительно каталога `config.json` (оригинальной папки установки IPS-MCP).
- `IPS_ENABLE_WRITE` выключен по умолчанию; delete-инструменты (`ips_prepare_delete_object`, `ips_commit_delete_object`) полностью удаляются.
- `ips-suite-mcp doctor --smoke` ожидает успешный `initialize` (`2025-06-18`) + `tools/list` и ноль инструментов `ips_prepare_*`/`ips_commit_*` при дефолтном конфиге.

---

## 4. Рассмотренные подходы

| Подход | Суть | Трейдофф | Решение |
|---|---|---|---|
| **A (выбран)** | Плоская структура `src/ips_mcp/` + один новый модуль `cache.py` (SQLite рядом с `config.json`, ленивый per-ID запрос при промахе) | Минимальный diff, ноль новых зависимостей, не тянет всю метамодель базы; на холодном кэше возможны N мелких GET при первом чтении пёстрого состава | **Принят** |
| **B** | Тот же SQLite, но bulk-прогрев списком (`/core/api/metadata/objectTypes` и т.п.) + ленивый fallback | 1 запрос на категорию на холодном кэше, но риск 403/тяжёлого ответа на большой базе и сложнее TTL-инвалидация | Отклонён |
| **C** | Пересборка `server.py` на пакеты `core/`, `tools/`, `schemas/` по образцу `aioips` | Проще вести к `mypy --strict`, но высокий объём изменений и риск регрессий без прямой выгоды для этапов 1–4 | Отклонён |

---

## 5. Детальный дизайн по этапам

### Этап 1. Гигиена, безопасность и Quality Gate

1. **Очистка внутренних данных:**
   - Убрать `192.168.80.70:8080`, `782041`, `775358`, `1406301`, `25fe60ea-a218-4278-90f0-542128d7ef03` и `C:\Users\fedor\...` из `README.md`, `config.example.json`, `opencode.json`, `src/ips_mcp/server.py`, `docs/IPS-MCP-CONTRACT.md`, `docs/SCRIPT-PAD-NOTES.md`, `tests/test_ips.py`.
   - В `opencode.json` оставить заглушки (`http://your-ips-host:8080`, `"0"`) и относительный или пустой `IPS_AUDIT_LOG` (без локального пути пользователя).
   - В `server.py`: `DEFAULTS["IPS_BASE_URL"] = ""`. В `init_config` запрашивать `IPS_BASE_URL` (если не задан в env) и проверять схему `http://` или `https://`; в `run()` завершаться с понятным сообщением, если `IPS_BASE_URL` пуст. Совместимость с `ips-suite-mcp` сохраняется: `add mcp` запускает `ips-mcp init --config <path>` интерактивно (`stdio: 'inherit'`), а `doctor --smoke` запускает `ips_mcp.server` уже поверх созданного `config.json`.
2. **Удаление delete-инструментов и мёртвого кода:**
   - Удалить `delete_prepare`, `delete_commit`, `ips_prepare_delete_object`, `ips_commit_delete_object` и соответствующие тесты.
   - Удалить неиспользуемые функции `create_by_prototype_prepare` / `create_by_prototype_commit` (создание по прототипу уже реализовано в `ips_prepare_create_object` / `ips_commit_create_object`).
3. **`.env.example` и синхронизация документации:**
   - Добавить `.env.example` со всеми актуальными ключами (`IPS_BASE_URL`, `IPS_LOGIN`, `IPS_PASSWORD`, `IPS_ROLE_TECHNO_ID`, `IPS_ROLE_PROG_ID`, `IPS_CACHE_DB`, `IPS_CACHE_TTL_HOURS`, `IPS_AUDIT_LOG`, `IPS_ENABLE_WRITE`, `IPS_DEBUG_MODE`).
   - Синхронизировать таблицу инструментов в `README.md` и `docs/IPS-MCP-CONTRACT.md` с реальным `tools/list` (добавить `ips_set_role` и `ips_clear_metadata_cache`, убрать delete и несуществующие имена `ips_auth_status`, `ips_get_object_info`, `ips_get_object_attribute_values`, `ips_prepare_create_by_prototype`).
4. **Линтеры, типы и CI:**
   - В `pyproject.toml` добавить optional group `dev = ["pytest", "ruff", "mypy"]` и секции `[tool.ruff]`, `[tool.mypy]` (нестрогий базовый профиль с постепенным ужесточением), `[tool.pytest.ini_options]`.
   - Добавить `.pre-commit-config.yaml` (`ruff check`, `ruff format --check`, `mypy src`, `pytest`) и `.github/workflows/ci.yml` (Python 3.10 + 3.12/3.13).

### Этап 2. Автокэш метаданных (`src/ips_mcp/cache.py`)

1. **Хранилище и жизненный цикл:**
   - По умолчанию `IPS_CACHE_DB = "metadata_cache.db"` (разрешается относительно каталога `config.json`, как `debug/` и `IPS_AUDIT_LOG`). При `IPS_CACHE_DB=""` используется SQLite `:memory:` (без записи на диск).
   - TTL по умолчанию `IPS_CACHE_TTL_HOURS = 24` (положительное число; при `0` автообогащение и чтение/запись кэша полностью отключаются — `get_name()` возвращает `None` без HTTP-запросов *(решение архитектора)*).
   - Таблица:
     ```sql
     CREATE TABLE IF NOT EXISTS metadata_cache (
         base_url TEXT NOT NULL,
         kind TEXT NOT NULL,
         item_id INTEGER NOT NULL,
         name TEXT NOT NULL,
         fetched_at REAL NOT NULL,
         PRIMARY KEY (base_url, kind, item_id)
     );
     ```
   - Операции с SQLite защищены `threading.Lock`, соединение открывается с `check_same_thread=False` и `timeout=5.0` (WAL mode для файловой БД). Ошибка открытия/записи файла кэша логируется в `stderr` и деградирует в in-memory кэш без падения сервера.
2. **Ленивое наполнение через IPS Web API (проверено по `swagger.json`):**
   - `object_types`: `GET /core/api/metadata/objectTypes/{id}` → `entity.objectTypeName` (fallback `entity.objectName`).
   - `attribute_types`: `GET /core/api/metadata/attributeTypes/{id}` → `entity.name`.
   - `relation_types`: `GET /core/api/metadata/relationTypes/{id}` → `entity.description` (fallback `entity.typeName`).
   - `lifecycle_steps`: `GET /core/api/metadata/lifeCycleSteps/{id}` → `entity.name`.
   - При промахе или истечении TTL `MetadataCache.get_name(kind, item_id)` делает запрос через `client.request("GET", ...)`, сохраняет имя в SQLite и возвращает его.
   - При `IpsError`, пустом `entity` или отсутствии имени — не падает, запоминает промах в краткоживущем in-memory negative cache (TTL 5 мин) и возвращает `None` (инструмент отдаёт объект/атрибут с числовым ID без `*Name`).
   - В `decorate_object` добавить подстановку `lcStepName` для `lcStep` (если присутствует и резолвится).
   - Внутренние ленивые запросы кэша метаданных к `/core/api/metadata/*/{id}` выполняются в обход `debug_hook` (флаг `_internal=True` в `client.request()`), чтобы холодный кэш не засорял `http`-список в `DebugLog` и не ломал воспроизводимость `cases/*.md`; прямые вызовы `ips_get_object_type`/`attribute_type`/`relation_type` по-прежнему журналируются *(решение архитектора)*.
3. **Сброс кэша:**
   - Новый read-only MCP tool `ips_clear_metadata_cache` с опциональным `kind` (`"all" | "object_types" | "attribute_types" | "relation_types" | "lifecycle_steps"`, default `"all"`). Удаляет записи только для текущего `base_url` и сбрасывает negative cache. Возвращает `{"baseUrl": ..., "kind": ..., "cleared": <int>}`.
   - CLI-подкоманда `ips-mcp clear-cache [--config <path>] [--all]` для ручного сброса без запуска MCP-клиента: по умолчанию очищает записи для `IPS_BASE_URL` из конфига/env, с `--all` очищает всю таблицу `metadata_cache` без требования `IPS_BASE_URL` *(решение архитектора)*.
4. **Удаление `gloss`:**
   - Удалить `gloss/generate_gloss.py`, `gloss/generated/schema.sql`, `load_gloss()` и параметр `IPS_GLOSS_DB`.
   - Оставить в `ips.py` совместимость сигнатур декораторов (`decorate_object`, `decorate_relation`, `decorate_attrs`, `decorate_composition`, `resolve_object_links`) с объектом кэша (или dict в юнит-тестах — единый хелпер lookup, чтобы старые тесты легко адаптировались или работали напрямую).

### Этап 3. Надёжность HTTP-клиента (`src/ips_mcp/ips.py`)

1. **Таймауты:**
   - Явный `httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=10.0)` в `IpsClient.__init__` (с параметрами `connect_timeout=10.0, read_timeout=30.0`).
   - `httpx.TimeoutException` маппится в `IpsError(0, "таймаут запроса к IPS (...)", path)` с понятным текстом.
2. **Ретраи и `429 Too Many Requests`:**
   - Read-запросы (`_retry=True`): до 3 попыток (1 основная + 2 повтора) с экспоненциальной задержкой (`0.5s`, `1.0s`).
   - На `429`: если есть заголовок `Retry-After` (целые секунды или HTTP-дата), ждать указанное время (с верхним порогом `30.0s`), иначе backoff.
   - На `5xx` и `httpx.HTTPError`: backoff и повтор.
   - На `401`: однократный refresh / повторный authenticate (как сейчас).
   - На прочие `4xx`: без повторов.
   - **Write / `mutation()`:** строго `_retry=False, _no_auth_retry=True` — никаких повторов на `429`, `5xx`, таймауты или `401`.
3. **Единые ошибки без стек-трейсов:**
   - Добавить `429` в `ERROR_TEXTS`.
   - `_authenticate()` перехватывает `httpx.HTTPError` и статусы `>= 400` и поднимает `IpsError` (без утечки сырых исключений `httpx` и без попадания пароля/токена в текст ошибки).

### Этап 4. Качество MCP-слоя и релиз

1. **Единый стандарт `description` и `inputSchema`:**
   - Каждый инструмент описывает: назначение, когда **не** вызывать, ограничения (пагинация `1..1000`, `max_depth`/`max_nodes`, лимит `cap=10` для `ftObjectLink`), и для `ips_commit_*` — одноразовость и запрет слепого повтора при `unknown`/`partial_unknown`.
   - В `inputSchema` зафиксировать `additionalProperties: false` и явные `minimum`/`maximum` на числовых параметрах для надёжной работы из Code Mode. Для `ips_get_composition_tree`: `max_depth` (`1..20`, default `3`) и `max_nodes` (`1..5000`, default `500`), выход за границы отклоняется в Python с `IpsError(400)` *(решение архитектора)*.
2. **Read-only live smoke-тесты (`tests/test_live.py`):**
   - Помечены `@pytest.mark.live`; исключены из дефолтного `pytest` (`addopts = "-m 'not live'"`).
   - При запуске `pytest -m live` проверяют против стенда из `config.json`/env: `ips_get_current_user`, `ips_get_server_version`, `ips_get_lifecycle`, и (если задан `IPS_LIVE_OBJECT_ID`) `ips_get_object` + `ips_get_object_attributes` + срабатывание автокэша.
3. **Версионирование и `CHANGELOG.md`:**
   - Добавить `CHANGELOG.md` (Keep a Changelog).
   - Поднять версию до `0.2.0` в `pyproject.toml`; в `McpServer.handle("initialize")` читать версию из `importlib.metadata.version("ips-mcp")` с fallback `"0.2.0"`.

---

## 6. Что остаётся на усмотрение реализации

- Точный набор правил `ruff` (рекомендуется базовый `E, F, I, UP, B` с `line-length = 100` или `120` под существующий стиль `server.py`).
- Способ инъекции `sleep` в `IpsClient` (например, параметр `_sleep=time.sleep` или monkeypatch) для мгновенных тестов `429`/backoff без реального ожидания.
- Форматирование вывода `ips-mcp clear-cache` в `stderr`.