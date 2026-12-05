# Архитектура MCP-сервера анализа загрузок ODS (`DEV` / `TEST` / `PROD`)

## 1. Цель и принцип работы

Read-only MCP-сервер `ahd-ods-loads` позволяет AI-агенту (в Cursor, VS Code, Antigravity и др.) **самостоятельно генерировать и выполнять `SELECT`-запросы** к таблицам фреймворка загрузки слоя **ODS** (DAG `ods_main`) в PostgreSQL, переключаясь между тремя средами: **`DEV`**, **`TEST`** и **`PROD`**.

Ключевая идея:
- Вместо жёстко зашитых доменных инструментов агент опирается на единую спецификацию таблиц [meta_schema_tables.md](tables/meta_schema_tables.md) (5 таблиц `meta_schema` + механизм Watermarks) и при необходимости живую интроспекцию `describe_meta_schema`.
- Агент сам строит нужные `SELECT` / `JOIN` / агрегации и выполняет их через защищённый инструмент `query_meta_schema`.
- В каждой среде (`DEV`, `TEST`, `PROD`) используется отдельное read-only подключение PostgreSQL (`AHD_PG_DSN_DEV`, `AHD_PG_DSN_TEST`, `AHD_PG_DSN_PROD`) и общая схема `meta_schema`.

---

## 2. Схема архитектуры

```mermaid
flowchart LR
    Agent["DE IDE / AI Agent"] -->|"1. get_meta_schema_docs / Resource"| Docs["tables/meta_schema_tables.md"]
    Agent -->|"2. set_environment / query_meta_schema(sql, env?)"| MCP["AHD ODS MCP Server (MCPServer)"]
    MCP --> Guard["SqlGuard (AST, meta_schema, LIMIT)"]
    Guard --> Router["MultiEnvMetaDb (Lazy Pools)"]
    Router -->|"DEV"| PG_DEV["PostgreSQL DEV (meta_schema, RO)"]
    Router -->|"TEST"| PG_TEST["PostgreSQL TEST (meta_schema, RO)"]
    Router -->|"PROD"| PG_PROD["PostgreSQL PROD (meta_schema, RO)"]
```

Структура кода (`src/ahd_mcp/`):
- `config.py` — конфигурация `DEV` / `TEST` / `PROD` DSN, лимитов и пути к документации (`AHD_*`).
- `sql_guard.py` — AST-валидатор PostgreSQL-запросов на базе `sqlglot`.
- `db.py` — `MultiEnvMetaDb` с ленивым созданием `asyncpg`-пулов по средам в режиме `read-only` и переключением активной среды.
- `server.py` — `MCPServer` (`mcp` 2.x) с 5 инструментами, 1 ресурсом и 1 промптом.

---

## 3. Контракт MCP-интерфейса

### Tools

| Инструмент | Аннотация | Параметры | Назначение |
| :--- | :--- | :--- | :--- |
| `list_environments` | `readOnly=True` | `—` | Показать среды `DEV` / `TEST` / `PROD`, какие настроены и какая активна сейчас |
| `set_environment` | `destructive=False`, `idempotent=True` | `env: str` | Переключить активную среду сервера (`DEV`, `TEST`, `PROD`); на БД не влияет |
| `get_meta_schema_docs` | `readOnly=True` | `—` | Вернуть содержимое `tables/meta_schema_tables.md` (5 таблиц, связи, `session_failed`, Watermarks) |
| `describe_meta_schema` | `readOnly=True` | `env: str \| None = None` | Живая интроспекция таблиц, колонок и комментариев `meta_schema` в выбранной среде |
| `query_meta_schema` | `readOnly=True` | `sql: str`, `env: str \| None = None`, `limit: int \| None = None` | Выполнить сгенерированный агентом read-only SQL в активной или явно указанной среде |

### Resource и Prompt
- **Resource**: `ahd://ods/meta-schema-docs` — содержимое `tables/meta_schema_tables.md` (`text/markdown`).
- **Prompt**: `analyze_ods_loads(question, env="")` — пошаговый сценарий: проверить среду → прочитать `get_meta_schema_docs` → сгенерировать и выполнить `SELECT` → явно указать среду в ответе.

### Работа со средами (`stdio` vs `streamable-http`)
- Пулы подключений к `DEV`, `TEST`, `PROD` создаются **лениво** при первом обращении к среде. Если часть DSN не заполнена, сервер всё равно запускается.
- В локальном режиме `stdio` (один пользователь = один процесс) удобно переключать среду через `set_environment("TEST")`.
- В сетевом режиме `streamable-http` при одновременной работе нескольких инженеров рекомендуется передавать параметр `env` явно в каждом вызове `query_meta_schema` и `describe_meta_schema`.
- Ответы `describe_meta_schema` и `query_meta_schema` всегда содержат поле `env`.

---

## 4. Безопасность и защита контекста

1. **Уровень PostgreSQL**: отдельные read-only учётные записи для `DEV`/`TEST`/`PROD` + настройки пула `default_transaction_read_only=on`, `statement_timeout=5000`, `search_path=meta_schema`.
2. **Уровень AST (`sqlglot`)**:
   - разрешён только один SQL-оператор (`SELECT`, `WITH ... SELECT`, `UNION`/`INTERSECT`/`EXCEPT` или `EXPLAIN` без `ANALYZE`);
   - запрещены `SELECT INTO`, обращения к другим схемам/каталогам и опасные функции (`pg_sleep`, `pg_terminate_backend`, `lo_import`, `dblink` и т.д.);
   - любой `SELECT` автоматически ограничивается внешним `LIMIT` (по умолчанию `100`, максимум `500`).
3. **Защита контекста LLM**: длинные строковые поля (например, `message` или `params`) усекаются до `AHD_MAX_CELL_CHARS` (по умолчанию `2000` символов).

---

## 5. Проверка и запуск локально

1. Скопировать `.env.example` в `.env` и заполнить `AHD_PG_DSN_DEV`, `AHD_PG_DSN_TEST`, `AHD_PG_DSN_PROD`.
2. Создать/активировать conda-окружение (Python 3.12+) и установить пакет с dev-зависимостями:
   ```bash
   conda create -n ahd-mcp python=3.12 -y
   conda activate ahd-mcp
   pip install -e ".[dev]"
   ```
3. Проверить линтер и unit-тесты:
   ```bash
   ruff check src tests
   pytest
   ```
4. Запустить MCP-сервер (по умолчанию `stdio`):
   ```bash
   ahd-mcp
   ```

### Запуск в Docker (`streamable-http`)

1. Убедиться, что рядом с `docker-compose.yml` лежит заполненный `.env` (достаточно DSN для нужных сред; `AHD_TRANSPORT`, `AHD_HOST` и `AHD_PORT` уже задаются в `docker-compose.yml`).
2. Собрать и запустить контейнер:
   ```bash
   docker compose up -d --build
   docker compose logs -f
   ```
3. Остановить контейнер:
   ```bash
   docker compose down
   ```
4. Подключить **Cline** с `"type": "streamableHttp"` на `http://<хост-сервера>:8000/mcp`.
