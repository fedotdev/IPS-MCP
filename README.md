# IPS-MCP

MCP-сервер для доступа к [IPS Web API](https://www.intermech.ru/) — PLM/PDM платформе IPS 9.x.
Сервер транслирует типизированные MCP-инструменты в вызовы Web API, нормализует ответы для LLM
(числовые ID → читаемые имена, без служебных полей) и работает без клиентского IPS SDK.

Протокол MCP реализован на стандартной библиотеке (JSON-RPC 2.0 поверх stdio) — MCP SDK не используется.

## Возможности

- **Read-only инструменты**: объекты, безопасный поиск, состав, связи, метаданные, жизненный цикл.
- **Двухфазная запись** (опционально): `ips_prepare_* → ips_commit_*` для атрибута, checkout/finish checkout, создания объекта (в том числе по прототипу) и связи; одноразовое подтверждение.
- **JWT-авторизация**: lazy-вход и refresh после `401` без гонок; повтор только на сетевые ошибки и 5xx, не на 4xx и не на запись.
- **Надёжность HTTP**: обработка `429` (`Retry-After` + экспоненциальный backoff), явные таймауты connect/read/write/pool, единые ошибки без стек-трейсов и без утечки секретов.
- **Автокэш метаданных**: ID типов/атрибутов/связей/шагов ЖЦ дополняются именами через ленивый SQLite-кэш (`IPS_CACHE_DB`, `IPS_CACHE_TTL_HOURS`, сброс `ips_clear_metadata_cache`).
- **`ftObjectLink` разворачивается** в `{id, objectType, objectTypeName, caption}` (до 10 ссылок на вызов).
- **Пагинация** list-инструментов: `{items, total, page, page_size, has_more}`.
- **Дерево состава** с лимитами глубины и числа узлов и защитой циклов.
- **JSONL-аудит** каждого вызова без токенов (`IPS_AUDIT_LOG`).
- **DEBUG MODE** (`IPS_DEBUG_MODE`): полные результаты и HTTP-ответы в локальном журнале, кейсы с выводами и подтверждающими вызовами для helper suite.
- **Мета-диспетчер Web API**: `ips_api_search` / `ips_api_describe` / `ips_api_call` (всегда) и `ips_api_prepare` / `ips_api_commit` (при записи) дают доступ ко всем 744 операциям IPS Web API через предсобранный каталог `api_catalog.json`, с сохранением бинарных/файловых ответов в `IPS_DOWNLOAD_DIR`.
- Ошибки IPS возвращаются читаемым текстом (`IPS: атрибут 1066 не найден (id=1001)`), без стек-трейсов.

## Инструменты

| Домен | Инструмент |
|---|---|
| Сессия | `ips_get_current_user`, `ips_get_server_version`, `ips_set_role` |
| Объекты | `ips_get_object`, `ips_get_object_attributes` |
| Состав | `ips_get_composition`, `ips_get_composition_filtered`, `ips_get_composition_tree` |
| Связи | `ips_get_relation`, `ips_get_relation_attributes` |
| Метаданные | `ips_get_object_type`, `ips_get_attribute_type`, `ips_get_relation_type`, `ips_get_lifecycle` |
| Поиск | `ips_search_objects` |
| Кэш | `ips_clear_metadata_cache` |
| Диспетчер API | `ips_api_search`, `ips_api_describe`, `ips_api_call` (и `ips_api_prepare` / `ips_api_commit` при записи) |
| Запись* | `ips_prepare_checkout_object` / `ips_commit_checkout_object`, `ips_prepare_finish_checkout` / `ips_commit_finish_checkout`, `ips_prepare_update_attribute` / `ips_commit_update_attribute`, `ips_prepare_create_object` / `ips_commit_create_object`, `ips_prepare_create_relation` / `ips_commit_create_relation` |
| Локальные кейсы (`IPS_DEBUG_MODE=true`) | `ips_save_debug_case` |

\* Все write tools доступны только при `IPS_ENABLE_WRITE=1`.

> По умолчанию сервер — strictly read-only. Запись включена явным флагом и ограничена подтверждёнными операциями над атрибутами, объектами и связями. Delete-инструменты отсутствуют.

## Требования

- Python 3.10+
- `httpx` — единственная зависимость

## Установка

```bash
pip install -e .
ips-mcp init
```

`init` создаёт `config.json` в корне проекта, читая значения из одноимённых переменных
окружения, а недостающие (`IPS_LOGIN`, `IPS_PASSWORD`) спрашивает в терминале.
Пароль вводится без отображения. Существующий `config.json` не перезаписывается
без `--force` — в нём пароль.

```bash
ips-mcp init --config /path/to/config.json   # другой путь
ips-mcp init --force                        # перезаписать
```

## Конфигурация

Секреты и параметры собираются в единый файл `config.json` в корне проекта
(в git не хранится; шаблоны для копирования — `config.example.json` и `.env.example`):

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

Файл ищется в корне проекта независимо от текущего каталога, другой путь задаётся
переменной `IPS_CONFIG`. Относительные `IPS_CACHE_DB` и `IPS_AUDIT_LOG` разрешаются
от каталога самого `config.json`, поэтому конфиг можно переносить вместе с проектом.
Одноимённые переменные окружения имеют приоритет над файлом — секреты можно выносить
из файла в env (CI/IDE и т.п.); пример — `.env.example`.

| Поле / env | Обязательно | Описание |
|---|---|---|
| `IPS_LOGIN` | да | Имя пользователя IPS |
| `IPS_PASSWORD` | да | Пароль пользователя IPS |
| `IPS_BASE_URL` | да | Адрес IPS Web API (http:// или https://), например `http://your-ips-host:8080` |
| `IPS_ROLE_TECHNO_ID` | нет | ID роли для чтения (инструмент `ips_set_role {"role": "techno"}`); fallback — `IPS_ROLE_ID` |
| `IPS_ROLE_PROG_ID` | нет | ID роли для записи (`ips_set_role {"role": "prog"}`); fallback — `IPS_ROLE_TECHNO_ID` |
| `IPS_ROLE_ID` | нет | Устаревшее: роль при входе (по умолчанию `0`), если не заданы роли выше |
| `IPS_CACHE_DB` | нет | Путь к SQLite-кэшу метаданных (по умолчанию `metadata_cache.db`); `""` = только в памяти |
| `IPS_CACHE_TTL_HOURS` | нет | Время жизни записей кэша в часах (по умолчанию `24`); `0` отключает автообогащение |
| `IPS_AUDIT_LOG` | нет | Путь к JSONL-журналу вызовов (пусто = не писать) |
| `IPS_ENABLE_WRITE` | нет | `true` включает write-инструменты |
| `IPS_DEBUG_MODE` | нет | `true` включает подробный журнал и инструмент `ips_save_debug_case`; по умолчанию `false` |
| `IPS_DOWNLOAD_DIR` | нет | Каталог сохранения бинарных/файловых ответов (по умолчанию `downloads`; относительный путь — от каталога `config.json`) |
| `IPS_MAX_DOWNLOAD_MB` | нет | Максимальный размер скачиваемого файла в МБ (`1..500`, по умолчанию `50`; невалидное значение → предупреждение и `50`) |

Кэш метаданных наполняется лениво через IPS Web API и хранит имена по ключу
`base_url`. Сбросить его можно инструментом `ips_clear_metadata_cache` (read-only)
или CLI-командой `ips-mcp clear-cache [--config <path>] [--all]` без запуска MCP-клиента.

Инструмент `ips_set_role` регистрируется, только если задан `IPS_ROLE_TECHNO_ID`
или `IPS_ROLE_PROG_ID`; без этих ролей переключение роли недоступно.

### DEBUG MODE: накопление опыта для helper suite

В `config.json` установите `"IPS_DEBUG_MODE": true` и перезапустите процесс MCP.
Переменная окружения `IPS_DEBUG_MODE` имеет приоритет; как и для write-флага,
значения `1`, `true`, `yes`, `on` включают режим. При `false` новый журнал не ведётся,
инструмент сохранения кейсов не регистрируется. Уже сохранённые материалы остаются доступными.

Сервер создаёт каталог `debug` **рядом с используемым config.json**, независимо от рабочего каталога:

```text
debug/
├── sessions/<UTC-время>-<session-id>.jsonl  # автоматически: каждый tools/call
└── cases/<case-id>.md                     # итог задачи через ips_save_debug_case
```

- Журнал сохраняет параметры, полный результат или ошибку, длительность, базу IPS,
  версию сервера, роль, последовательность HTTP-запросов/ответов и повторных попыток.
  Записываются именно полученные данные: пагинация и лимиты обхода остаются действующими.
- Каждый ответ получает `DEBUG evidence_call_id` в отдельном текстовом блоке и
  `_meta.ips_debug` с ID вызова, сессии и путём к журналу. Основной JSON-ответ сохраняет свой формат.
- Помощник получает инструкцию в `initialize` и напоминание в ответах: после задачи
  сравнить находки с helper suite и существующими кейсами, вызвать `ips_save_debug_case`
  с заголовком, итогом, выводами и ID подтверждающих вызовов. `summary` должен описывать
  задачу, рабочие шаги, неудачные попытки, новые факты и границы применимости.
- Итоги кейсов: `success`, `failure`, `partial`, `unknown`. Сервер подставляет реальные
  записи текущего процесса в порядке выполнения. Выдуманные ID отклоняются;
  `preview`, ошибка или неизвестный исход завершающего вызова не подтверждают `success`.
  Успешный вызов подтверждает ответ API; достижение цели задачи оценивает помощник.
- Автоматический журнал работает даже без итогового кейса. Семантическое сравнение
  с руководствами и формулировку выводов выполняет помощник через инструмент,
  а не Python-сервер. Сохранение кейса пишет только локальный файл и доступно
  независимо от `IPS_ENABLE_WRITE`.
- Тела запросов/ответов аутентификации и HTTP-заголовки не журналируются.
  Поля с именами password/token/secret и известные секреты текущего клиента маскируются
  в журнале, кейсах и, при включённом DEBUG, в обычном аудите.
- Ошибка DEBUG-журнала отмечается в stderr и дополнительном блоке ответа; она
  не меняет результат операции IPS и не повторяет её. Если не удалось записать
  итоговый кейс, `ips_save_debug_case` возвращает ошибку.

Журналы и кейсы содержат данные предприятия, не обрезаются и автоматически не удаляются.
Каталог `debug/` исключён из git. Для повторного использования ищите подходящие
`cases/*.md`, сверяйте базу/версию/роль и читайте подтверждающие ответы внутри кейса.
Точка входа из установленного helper suite — `references/from-ips-mcp/README.md`.

## Запуск

```bash
ips-mcp
```

Сервер читает MCP-запросы (JSON-RPC 2.0) из stdin построчно и отвечает в stdout —
стандартный stdio-транспорт MCP, подходит для любого MCP-клиента.

Или напрямую из любого каталога (после `pip install -e .`):

```bash
python -m ips_mcp.server
```

## Запись (двухфазная)

Write-инструменты отключены по умолчанию. При `IPS_ENABLE_WRITE=1` любой write проходит два шага:

```text
ips_prepare_update_attribute(object_id, attribute_id, value)
    → preview текущего значения + одноразовый request_id (запись НЕ выполняется)

ips_commit_update_attribute(request_id)
    → повторная проверка старого значения → checkout → edit → attributes
    → saveChanges → checkIn → verify-read

ips_prepare_checkout_object(object_id) → ips_commit_checkout_object(request_id)
    → отдельный checkout; используйте полученный workingCopyId без изменений
ips_prepare_create_object(object_type_id|prototype_id, ...) → ips_commit_create_object(request_id)
    → POST /objects → commitCreation; по prototype_id — CreateByPrototype → commitCreation(relatedObjectIds из ответа API)
ips_prepare_finish_checkout(working_copy_id, action=checkin|cancel)
    → ips_commit_finish_checkout(request_id)
```

- Коммит автоматически делает `cancelChanges`, если операция упала после checkout.
- Write-запросы **не ретраятся** (в отличие от чтения).
- Одноразовый `request_id` исключает повторную запись по одному подтверждению.
- `ips_prepare_*` не вызывает side-эффектов в IPS; запись выполняется только соответствующим `ips_commit_*`.
- Ошибка после начала create возвращается как `partial_unknown`: результат в IPS неизвестен, повторять commit нельзя.
- Создание по прототипу сохраняет отрицательные `relatedObjectIds` из ответа `CreateByPrototype` и передаёт их в `commitCreation`; при неизвестном результате сверяйте рабочую копию и не повторяйте.
- Создание связи через `ips_commit_create_relation` напрямую меняет состав; автоматических checkout/checkin родителя нет.
- Для безопасного изменения состава сначала выполните checkout родителя, передайте его workingCopyId как `project_version_id` при создании связи, затем завершите checkout через finish tools.
- Checkin делает saveChanges, затем checkIn. При partial/unknown исходе ничего не повторяйте вслепую; проверьте состояние через read tools.
- Checkout/finish и relation требуют активного checkout, записанного в памяти этого процесса; arbitrary workingCopyId отклоняется, а активные leases теряются после рестарта.

> Комментарий к «Действиям над объектом» в IPS не передаётся: проверенный Swagger Web API
> не содержит параметра комментария у этих endpoint'ов. Зачем сделано изменение — в аудит-логе MCP.

## Мета-диспетчер Web API (v0.3.0)

Пять компактных инструментов дают доступ практически ко всему IPS Web API (744 операции)
через предсобранный каталог `src/ips_mcp/api_catalog.json` — без регистрации сотен отдельных MCP-инструментов:

- `ips_api_search` — поиск по каталогу (текст, тег, HTTP-метод, класс доступа `read`/`write`/`blocked`) с пагинацией;
- `ips_api_describe` — полная карточка операции (путь, параметры, схемы, `access`, `risk`/`block_reason`);
- `ips_api_call` — выполнение только `read`-операций. Бинарный/файловый ответ сохраняется на диск через `save_to`;
- `ips_api_prepare` / `ips_api_commit` — двухфазная запись (только при `IPS_ENABLE_WRITE=1`): preview без отправки и одноразовое подтверждение.

Класс `access` задан правилом «default-write»: все `GET` — `read`, не-`GET` без явного
read-allowlist — `write`. Endpoint'ы `Auth`/`Sso` и `multipart/form-data` загрузки всегда
`blocked` (токены и локальные файлы через этот мост не передаются).

Сохранение файлов (`save_to` — относительный путь внутри `IPS_DOWNLOAD_DIR`) защищено от
path traversal (`..`, абсолютные пути, выход за каталог), ограничено `IPS_MAX_DOWNLOAD_MB`
(стриминг, без переполнения памяти), не перезаписывает существующий файл без `overwrite=true`
и пишет атомарно (`.tmp` → `replace`). Бинарные байты не попадают ни в MCP-ответ, ни в
DEBUG-журнал — только метаданные (`saved_path`, `size_bytes`, `content_type`, `sha256`).

## Кэш метаданных

Имена типов объектов, атрибутов, связей и шагов жизненного цикла подставляются
автоматически: при первом обращении к ID сервер делает запрос к IPS Web API
(`/core/api/metadata/.../{id}`) и сохраняет имя в локальном SQLite-кэше
(`metadata_cache.db`, ключ — `base_url`). В пределах TTL (`IPS_CACHE_TTL_HOURS`,
по умолчанию 24 ч) повторных запросов нет; при промахе объект/атрибут отдаётся
с числовым ID без `*Name`.

Сброс кэша:

- инструмент `ips_clear_metadata_cache` (опционально `kind`: `all`, `object_types`,
  `attribute_types`, `relation_types`, `lifecycle_steps`) — read-only, чистит только
  записи текущего `base_url`;
- CLI без запуска MCP-клиента: `ips-mcp clear-cache [--config <path>] [--all]`
  (`--all` чистит всю таблицу независимо от `IPS_BASE_URL`).

`IPS_CACHE_TTL_HOURS=0` отключает автообогащение и чтение/запись кэша полностью.
Сервер работает и без кэша — просто без подстановки имён.

## Тесты

```bash
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy src
python -m pytest              # unit + интеграция, без live
python -m pytest -m live      # read-only smoke против реального IPS
```

Юнит-тесты покрывают вход и refresh по `401`, повтор сетевых ошибок и `429`,
`cancelChanges` при падении write, пагинацию, разворачивание ссылок, одноразовость
подтверждения и стандарт MCP-схем — на `httpx.MockTransport`, без реального сервера IPS.
Live-тесты (`tests/test_live.py`) помечены `@pytest.mark.live`, исключены из дефолтного
прогона и требуют `config.json`/env (`IPS_BASE_URL`, `IPS_LOGIN`, `IPS_PASSWORD`);
они read-only: `ips_get_current_user`, `ips_get_server_version`, `ips_get_lifecycle`,
и при заданном `IPS_LIVE_OBJECT_ID` — `ips_get_object` + `ips_get_object_attributes`.
DEBUG-проверки покрывают флаг и env-приоритет, запуск stdio из другого каталога,
полные результаты/ошибки/ретраи, маскирование секретов, валидацию доказательств,
различение preview/unknown/partial и сохранение исхода операции при сбое записи журнала.
Результаты проверки DEBUG и команды — [docs/DEBUG-MODE-TESTS.md](docs/DEBUG-MODE-TESTS.md).

## Структура

```
src/ips_mcp/
├── server.py      # MCP-сервер (stdio, JSON-RPC), реестр tools, write-flow, аудит
├── cache.py       # ленивый SQLite-кэш имён метаданных (MetadataCache)
├── debug.py       # DEBUG-журнал, маскирование секретов, Markdown-кейсы
├── ips.py         # HTTP-клиент IPS: JWT, ретраи, маппинг, пагинация, write, стриминг
├── api_dispatch.py   # мета-диспетчер Web API (search/describe/call/prepare/commit)
└── api_catalog.json  # предсобранный каталог всех 744 операций Web API
docs/
└── IPS-MCP-CONTRACT.md # контракт tool → endpoint, DTO, правила нормализации
tests/test_ips.py
tests/test_cache.py
tests/test_debug.py
tests/test_live.py
```

## Безопасность

- Write по умолчанию отключён и доступен только при явном `IPS_ENABLE_WRITE=1`.
- Токены IPS живут только в памяти и не попадают ни в ответы MCP, ни в аудит.
- Пароль хранится только в `config.json` (в `.gitignore`) либо в переменной окружения; в ответах MCP и аудит-логе его нет.
- Права на операции остаются в IPS Web API; мост не дублирует бизнес-логику и не расширяет права.

## Ограничения

- Кэш метаданных привязан к конкретной базе IPS через `base_url`; между базами записи не смешиваются.
- `ftObjectLink` разворачивается до 10 ссылок на вызов и возвращает `caption`, а не полный набор атрибутов.
- При ошибке между create и commit состояние возвращается как `partial_unknown`; delete-компенсация не выполняется.
