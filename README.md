<div align="center">

# IPS-MCP

[![CI](https://img.shields.io/github/actions/workflow/status/fedotdev/IPS-MCP/ci.yml?style=flat-square&label=CI)](https://github.com/fedotdev/IPS-MCP/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-%3E%3D3.10-3776ab?style=flat-square&logo=python&logoColor=white)
![Version](https://img.shields.io/badge/version-0.3.0-blue?style=flat-square)
![Dependencies](https://img.shields.io/badge/dependencies-httpx%20only-brightgreen?style=flat-square)
![MCP](https://img.shields.io/badge/MCP-stdio%20%2F%20JSON--RPC%202.0-orange?style=flat-square)

**MCP-сервер, который подключает LLM-агентов к PLM/PDM-системе [Intermech IPS 9.x](https://www.intermech.ru/) через Web API, без клиентского IPS SDK и без MCP SDK.**

[Возможности](#возможности) • [Быстрый старт](#быстрый-старт) • [Конфигурация](#конфигурация) • [Инструменты](#инструменты) • [Мета-диспетчер API](#мета-диспетчер-web-api) • [Запись](#двухфазная-запись) • [Режим отладки](#режим-отладки-debug) • [Разработка](#разработка-и-тесты)

</div>

**IPS-MCP** транслирует типизированные MCP-инструменты в запросы IPS Web API, нормализует ответы для LLM (разворачивает числовые ID метаданных в читаемые имена и ссылки `ftObjectLink` в карточки) и открывает доступ ко всем **744 операциям** Swagger API через компактный мета-диспетчер.

> [!TIP]
> Набор правил, скиллов, руководств и инструкций для агентов, работающих с этим MCP, находится в репозитории [ips-helper-suite](https://github.com/fedotdev/ips-helper-suite).

> [!IMPORTANT]
> По умолчанию сервер работает строго в режиме **read-only** (`IPS_ENABLE_WRITE=false`). Чтобы записывать данные, включите явный флаг: тогда операции проходят в два шага (`prepare → commit`) с одноразовым `request_id`.

## Возможности

- **Минималистичный стек**: Python 3.10+, JSON-RPC 2.0 поверх `stdio` на стандартной библиотеке. Единственная runtime-зависимость: `httpx`.
- **Полное покрытие IPS Web API**: 5 инструментов мета-диспетчера работают с предсобранным каталогом `api_catalog.json` (744 операции, 44 тега) и не раздувают список MCP-тулов.
- **Безопасные загрузки**: сервер стримит бинарные ответы в `IPS_DOWNLOAD_DIR`, проверяет лимит `IPS_MAX_DOWNLOAD_MB` на лету, блокирует path traversal и symlink-побеги и записывает файлы атомарно (`.tmp → replace`).
- **Надёжный HTTP и JWT**: клиент авторизуется лениво и обновляет токен по `401` без гонок. Запросы повторяются только при сетевых сбоях, `429` (`Retry-After`) и `5xx`, но никогда при `4xx` и никогда при мутациях.
- **Ленивый кэш метаданных**: локальный SQLite-кэш (`metadata_cache.db`) изолирует записи по `base_url`, хранит их в пределах TTL и сам подставляет названия типов объектов, атрибутов, связей и этапов ЖЦ.
- **Читаемые ответы для LLM**: списки отдаются постранично (`{items, total, page, page_size, has_more}`), ссылки `ftObjectLink` разворачиваются до 10 штук на вызов, дерево состава обходится с лимитами и защитой от циклов, а ошибки приходят обычным текстом без стек-трейсов и токенов.
- **Аудит и режим отладки**: сервер пишет JSONL-аудит вызовов (`IPS_AUDIT_LOG`), маскирует секреты и при `IPS_DEBUG_MODE=true` сохраняет проверяемые Markdown-кейсы.

## Быстрый старт

Для работы нужны Python **3.10+** и доступ к серверу **IPS Web API** (`http://` или `https://`).

### Установка и настройка

```bash
pip install -e .
ips-mcp init
```

Команда `ips-mcp init` создаёт `config.json` в корне проекта. Значения она берёт из одноимённых переменных окружения, а недостающие (`IPS_LOGIN`, `IPS_PASSWORD`, `IPS_BASE_URL`) спрашивает в терминале, скрывая ввод пароля.

```bash
ips-mcp init --config /path/to/config.json   # создать по другому пути
ips-mcp init --force                         # перезаписать существующий файл
```

> [!NOTE]
> Существующий `config.json` не перезаписывается без `--force` и исключён из git (`.gitignore`).

### Подключение к OpenCode

Добавьте сервер в `opencode.json`. Рекомендуемый ключ: `intermech-plm`, чтобы избежать дублирования `ips.ips_*`:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "intermech-plm": {
      "type": "local",
      "command": ["python", "-m", "ips_mcp.server"],
      "environment": {
        "PYTHONPATH": "src"
      }
    }
  }
}
```

> [!TIP]
> Не дублируйте `IPS_BASE_URL` и `IPS_ROLE_*` заглушками в `opencode.json`: переменные окружения имеют приоритет над `config.json` и перекроют реальные настройки.

### Ручной запуск

```bash
ips-mcp                     # точка входа после pip install -e .
python -m ips_mcp.server    # запуск напрямую из любого каталога
```

Сервер читает JSON-RPC 2.0 запросы из `stdin` построчно, отвечает в `stdout` и выводит диагностику в `stderr`.

## Конфигурация

Шаблоны конфига лежат в [`config.example.json`](config.example.json) и [`.env.example`](.env.example).

```json
{
  "IPS_LOGIN": "user_name",
  "IPS_PASSWORD": "user_password",
  "IPS_BASE_URL": "http://your-ips-host:8080",
  "IPS_ROLE_TECHNO_ID": 0,
  "IPS_ROLE_PROG_ID": 0,
  "IPS_CACHE_DB": "metadata_cache.db",
  "IPS_CACHE_TTL_HOURS": 24,
  "IPS_AUDIT_LOG": "",
  "IPS_ENABLE_WRITE": false,
  "IPS_DEBUG_MODE": false,
  "IPS_DOWNLOAD_DIR": "downloads",
  "IPS_MAX_DOWNLOAD_MB": 50
}
```

По умолчанию сервер ищет `<корень проекта>/config.json`, а другой путь задаёт переменная `IPS_CONFIG`. Относительные пути `IPS_CACHE_DB`, `IPS_AUDIT_LOG` и `IPS_DOWNLOAD_DIR` разрешаются от каталога `config.json`. Одноимённые переменные окружения всегда перекрывают значения из файла.

| Переменная / поле | Обязательно | По умолчанию | Описание |
|---|---|---|---|
| `IPS_BASE_URL` | да | нет | Адрес IPS Web API (`http://` или `https://`), например `http://your-ips-host:8080` |
| `IPS_LOGIN` | да | нет | Логин сервисного аккаунта IPS |
| `IPS_PASSWORD` | да | нет | Пароль сервисного аккаунта IPS |
| `IPS_ROLE_TECHNO_ID` | нет | `IPS_ROLE_ID` | ID роли для чтения (`ips_set_role {"role": "techno"}`) |
| `IPS_ROLE_PROG_ID` | нет | `IPS_ROLE_TECHNO_ID` | ID роли для записи (`ips_set_role {"role": "prog"}`) |
| `IPS_ROLE_ID` | нет | `0` | Устаревшее: роль при входе, если не заданы роли выше |
| `IPS_CACHE_DB` | нет | `metadata_cache.db` | Путь к SQLite-кэшу метаданных (`""`: только в памяти) |
| `IPS_CACHE_TTL_HOURS` | нет | `24` | TTL записей кэша в часах (`0` отключает автообогащение) |
| `IPS_AUDIT_LOG` | нет | `""` | Путь к JSONL-журналу вызовов (пусто: отключено) |
| `IPS_ENABLE_WRITE` | нет | `false` | `1`/`true`/`yes`/`on` включает write-инструменты |
| `IPS_DEBUG_MODE` | нет | `false` | `1`/`true`/`yes`/`on` включает DEBUG-журнал и `ips_save_debug_case` |
| `IPS_DOWNLOAD_DIR` | нет | `downloads` | Каталог, куда сохраняются файлы через `save_to` |
| `IPS_MAX_DOWNLOAD_MB` | нет | `50` | Лимит размера скачиваемого ответа в МБ (`1..500`) |

> [!NOTE]
> Инструмент `ips_set_role` регистрируется, только если задан `IPS_ROLE_TECHNO_ID` или `IPS_ROLE_PROG_ID`.

## Инструменты

При включённых ролях, записи и отладке сервер регистрирует **32 инструмента** (подробный контракт и DTO описаны в [`docs/IPS-MCP-CONTRACT.md`](docs/IPS-MCP-CONTRACT.md)):

| Домен | Инструменты | Режим |
|---|---|---|
| Сессия и роли | `ips_get_current_user`, `ips_get_server_version`, `ips_set_role` | read-only |
| Объекты | `ips_get_object`, `ips_get_object_attributes` | read-only |
| Состав | `ips_get_composition`, `ips_get_composition_filtered`, `ips_get_composition_tree` | read-only |
| Связи | `ips_get_relation`, `ips_get_relation_attributes` | read-only |
| Метаданные и поиск | `ips_get_object_type`, `ips_get_attribute_type`, `ips_get_relation_type`, `ips_get_lifecycle`, `ips_search_objects` | read-only |
| Кэш метаданных | `ips_clear_metadata_cache` | read-only |
| Мета-диспетчер API | `ips_api_search`, `ips_api_describe`, `ips_api_call` | read-only |
| Мета-диспетчер API (запись) | `ips_api_prepare`, `ips_api_commit` | `IPS_ENABLE_WRITE=true` |
| Специализированная запись | `ips_prepare_checkout_object` / `ips_commit_checkout_object`, `ips_prepare_finish_checkout` / `ips_commit_finish_checkout`, `ips_prepare_update_attribute` / `ips_commit_update_attribute`, `ips_prepare_create_object` / `ips_commit_create_object`, `ips_prepare_create_relation` / `ips_commit_create_relation` | `IPS_ENABLE_WRITE=true` |
| Локальные кейсы | `ips_save_debug_case` | `IPS_DEBUG_MODE=true` |

## Мета-диспетчер Web API

Пять инструментов дают доступ ко всем **744 операциям** (44 тега) IPS Web API через предсобранный каталог `src/ips_mcp/api_catalog.json`:

- **`ips_api_search`**: ищет операции по тексту, тегу, HTTP-методу и классу доступа (`read`/`write`/`blocked`) с пагинацией.
- **`ips_api_describe`**: возвращает карточку операции (путь, `path_params`, `query_params`, схему тела запроса, `access`, `risk`/`block_reason` и флаг `binary_response`).
- **`ips_api_call`**: выполняет только `read`-операции (`GET` и проверенный allowlist read-`POST`).
- **`ips_api_prepare` и `ips_api_commit`**: выполняют `write`-операции в два шага (работают только при `IPS_ENABLE_WRITE=true`).

### Классификация и безопасность каталога

Каталог классифицирован по правилу **default-write**: 516 `read`, 216 `write` и 12 `blocked`. Операции `Auth`/`Sso` (6 шт.) и загрузки `multipart/form-data` (6 шт.) всегда заблокированы.

Чтобы сохранить бинарный или крупный ответ на диск, передайте относительный путь `save_to` внутри `IPS_DOWNLOAD_DIR`. До отправки HTTP-запроса сервер отклоняет `..`, абсолютные пути, Windows drive/UNC, symlink-побеги и существующие файлы без `overwrite: true`. Сырые байты не попадают ни в MCP-ответ, ни в DEBUG-журнал: клиент получает только метаданные (`saved_path`, `size_bytes`, `content_type`, `sha256`).

## Двухфазная запись

При `IPS_ENABLE_WRITE=true` любая запись проходит в два шага:

```text
ips_prepare_* / ips_api_prepare  ──▶  preview изменений + одноразовый request_id (запись НЕ выполняется)
ips_commit_*  / ips_api_commit   ──▶  однократное выполнение без автоповторов + проверка состояния
```

В специализированном наборе нет отдельных `delete`-инструментов; удалить объект можно только через явный `ips_api_prepare` → `ips_api_commit` с пометкой `risk: "destructive"`. Инструмент `ips_commit_update_attribute` проводит цепочку `checkOut → edit → attributes → saveChanges → checkIn` и сам вызывает `cancelChanges`, если шаг после `checkOut` упал. `ips_commit_create_object` создаёт объект по `object_type_id` или клонирует его по `prototype_id` (`CreateByPrototype` + `commitCreation` с `relatedObjectIds`). `ips_commit_create_relation` и `ips_commit_finish_checkout` принимают только активный `workingCopyId`, полученный через `ips_commit_checkout_object` в текущем процессе.

> [!WARNING]
> При исходе `unknown` или `partial_unknown` одноразовый `request_id` уже потрачен. Не повторяйте запись вслепую: сначала проверьте фактическое состояние объекта read-only инструментами.

## Кэш метаданных

Сервер лениво подгружает названия типов и шагов ЖЦ из `/core/api/metadata/...` и хранит их в `metadata_cache.db` по ключу `base_url`. Сбросить кэш можно внутри MCP через read-only инструмент `ips_clear_metadata_cache` (параметр `kind`: `all`, `object_types`, `attribute_types`, `relation_types`, `lifecycle_steps`) либо из терминала без запуска MCP-клиента:

```bash
ips-mcp clear-cache [--config <path>] [--all]
```

## Режим отладки (DEBUG)

Если задать `"IPS_DEBUG_MODE": true` в `config.json` или env, сервер создаёт рядом с конфигом каталог `debug/` (исключён из git):

```text
debug/
├── sessions/<UTC-время>-<session-id>.jsonl  # каждый вызов tools/call + HTTP-трасса
└── cases/<case-id>.md                       # итоговые кейсы через ips_save_debug_case
```

В каждый ответ добавляются `DEBUG evidence_call_id` и `_meta.ips_debug`, при этом формат основного JSON не меняется. Тела аутентификации и HTTP-заголовки не пишутся, а секреты и токены маскируются. Инструмент `ips_save_debug_case` сохраняет локальный Markdown-кейс и проверяет реальные `evidence_call_ids` текущего процесса: итог `success` отклоняется, если завершающий вызов имеет статус `preview`, `error` или `unknown`.

## Структура проекта

```text
src/ips_mcp/
├── __init__.py       # версия пакета (__version__)
├── server.py         # MCP stdio-сервер, конфиг, реестр инструментов, write-flow, CLI
├── ips.py            # HTTP-клиент IPS: JWT, ретраи, нормализация, стриминг raw/binary
├── api_dispatch.py   # мета-диспетчер Web API (search / describe / call / prepare / commit)
├── api_catalog.json  # предсобранный каталог всех 744 операций Web API
├── cache.py          # ленивый SQLite-кэш метаданных (MetadataCache)
└── debug.py          # DEBUG-журнал, маскирование секретов, Markdown-кейсы
scripts/
└── build_api_catalog.py  # детерминированный генератор api_catalog.json из swagger.json
docs/
├── IPS-MCP-CONTRACT.md   # контракт tool → endpoint, DTO, правила нормализации
├── DEBUG-MODE-TESTS.md   # матрица проверок DEBUG MODE
└── SCRIPT-PAD-NOTES.md   # заметки по IPS Web API и Script Pad
tests/                    # unit-, интеграционные и read-only live-тесты
```

## Разработка и тесты

```bash
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy src
python -m pytest              # unit + интеграционные тесты (на httpx.MockTransport)
python -m pytest -m live      # read-only smoke-тесты против реального IPS
```

После обновления `swagger.json` пересоберите каталог (тест дрейфа `tests/test_api_catalog.py` проверяет совпадение):

```bash
python scripts/build_api_catalog.py
```

## Безопасность и ограничения

Токены IPS живут только в памяти процесса и не попадают в MCP-ответы, аудит и DEBUG-журнал. Сервер не обходит и не расширяет права IPS: все проверки ACL и ЖЦ выполняет сам IPS Web API. Ссылки `ftObjectLink` разворачиваются до 10 штук на вызов и возвращают `caption`, а не полную карточку объекта. Комментарий к «Действиям над объектом» в IPS Web API не передаётся (этого параметра нет в Swagger), поэтому контекст правки пишется в аудит-лог MCP.
