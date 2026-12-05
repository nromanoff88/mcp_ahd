# Документация таблиц `meta_schema` и механизма Watermarks (фреймворк загрузки ODS)

Единое описание таблиц схемы `meta_schema` в PostgreSQL, используемых фреймворком загрузки слоя **ODS** (DAG `ods_main`), а также механизма инкрементальных водяных меток (**Watermarks**).

## Сводка таблиц `meta_schema`

| Таблица | Назначение | Ключевые поля |
| :--- | :--- | :--- |
| `meta_schema.ods_load_settings` | Основная настроечная таблица параметров загрузки для каждой таблицы | `ods_settings_uuid` (ключ настроек), `ods_table_schema`, `ods_table_name` |
| `meta_schema.ods_load_settings_columns` | Маппинг колонок источника на колонки целевой таблицы ODS и состав `rkh` | `ods_settings_uuid`, `ods_column_name`, `rkh_flag` |
| `meta_schema.ods_load_session` | Журнал сессий загрузки в ODS (одна строка = одна загрузка) | `ods_load_session_id`, `ods_settings_uuid`, `session_failed` |
| `meta_schema.ods_load_session_logs` | Детальные поэтапные логи по каждой таске внутри сессии | `ods_load_session_id`, `code`, `run_id`, `task_id` |
| `meta_schema.watermarks` | Текущие значения водяных меток (WM) для каждой таблицы | `settings_uuid`, `last_load_session`, `wm_last_timestamp`, `wm_last_id` |

### Схема связей

```mermaid
erDiagram
    ods_load_settings {
        bigserial ods_load_settings_id
        uuid ods_settings_uuid PK
        text ods_table_schema
        text ods_table_name
        text connector_name
        text data_capture_type
        bool enabled_flag
    }
    ods_load_settings_columns {
        bigserial ods_load_settings_columns_id PK
        uuid ods_settings_uuid FK
        text ods_column_name
        text ods_column_type
        bool rkh_flag
        bool enabled_flag
    }
    ods_load_session {
        bigint ods_load_session_id PK
        timestamp session_start
        timestamp session_end
        bool session_failed
        uuid ods_settings_uuid FK
    }
    ods_load_session_logs {
        bigint ods_load_session_id FK
        text ods_table_schema
        text ods_table_name
        text code
        text message
        bigint row_count
        numeric duration_sec
        jsonb params
        text run_id
        text task_id
        text map_index
    }
    watermarks {
        text source_name
        text layer_name
        uuid settings_uuid FK
        timestamp wm_last_timestamp
        bigint wm_last_id
        bigint last_load_session FK
    }

    ods_load_settings ||--o{ ods_load_settings_columns : "ods_settings_uuid"
    ods_load_settings ||--o{ ods_load_session : "ods_settings_uuid"
    ods_load_settings ||--o{ watermarks : "settings_uuid"
    ods_load_session ||--o{ ods_load_session_logs : "ods_load_session_id"
    ods_load_session ||--o{ watermarks : "last_load_session"
```

---

## 1. `meta_schema.ods_load_settings`

Основная настроечная таблица, определяющая параметры загрузки для каждой таблицы.

| Колонка | Тип | Nullable | Описание | Диалект\* |
| :--- | :--- | :--- | :--- | :--- |
| `ods_load_settings_id` | `bigserial` | `NOT NULL` | Инкремент | — |
| `ods_settings_uuid` | `uuid` | `NOT NULL` | Уникальный идентификатор (вычисляется через `md5(connector_name\|\|'%' \|\|ods_table_schema\|\|'%' \|\|ods_table_name)::uuid`) | — |
| `ods_table_schema` | `text` | `NOT NULL` | Схема целевой таблицы ODS. Формат: `ods_schema_<connector_name>` (например, `ods_schema_arendadb`) | — |
| `ods_table_name` | `text` | `NOT NULL` | Имя целевой таблицы ODS (без суффикса). Формат: `<source_table_name>_<optional_postfix>` | — |
| `connector_name` | `text` | `NOT NULL` | Имя коннектора Trino для источника | `TRINO` |
| `connector_table_schema` | `text` | `NOT NULL` | Имя схемы в Trino (совпадает с именем схемы на источнике) | `TRINO` |
| `connector_table_name` | `text` | `NOT NULL` | Имя таблицы в Trino (совпадает с именем таблицы на источнике) | `TRINO` |
| `raw_read_parallel_number` | `int4` | `NULL` | Количество параллельных потоков загрузки. **ПОКА НЕ РАБОТАЕТ** | — |
| `raw_read_parallel_column` | `text` | `NULL` | Имя колонки для распараллеливания чтения с источника. На ней должен быть индекс на источнике. **ПОКА НЕ РАБОТАЕТ** | — |
| `data_capture_type` | `text` | `NOT NULL` | Тип захвата: `full`, `incremental`, `snapshot` | — |
| `pattern_capture` | `text` | `NOT NULL` | Паттерн захвата | — |
| `hard_delete_source_flag` | `bool` | `NOT NULL` | Признак наличия физического удаления строк в `connector_table_name`. Применимо ко всем `data_capture_type`. Допускается `default` | — |
| `soft_delete_clause_trino` | `text` | `NULL` | SQL-условие для пометки строк как удалённых (например, `status = 'deleted'`). Допускается `default` | `TRINO` |
| `where_clause_trino` | `text` | `NULL` | Необязательный дополнительный фильтр для исключения мусорных строк на источнике. Заполняется в диалекте Trino без предиката `WHERE` | `TRINO` |
| `watermark_clause_trino` | `text` | `NULL` | Условие для инкремента (использует WM). Заполняется в диалекте Trino без предиката `WHERE`. Только для `data_capture_type = incremental`. Допускается `default` | `TRINO` |
| `order_latest_clause_trino` | `text` | `NULL` | Условие сортировки при дедубликации по RKH загружаемого батча данных. Если не заполнено, то при получении из источника дублей по RKH будет происходить дедубликация случайным образом. Заполняется в диалекте Trino | `TRINO` |
| `cross_join_lateral_selects_trino` | `text[]` | `NULL` | Массив SQL-выражений для разворачивания массивов. Заполняется в диалекте Trino | `TRINO` |
| `select_wm_max_timestamp_sql` | `text` | `NULL` | SQL-запрос для вычисления `{{wm_max_timestamp}}`. Должен содержать колонку `wm_max_timestamp` типа `TIMESTAMP`. Заполняется в диалекте Trino. Допускается `default` | `TRINO` |
| `select_wm_min_timestamp_sql` | `text` | `NULL` | SQL-запрос для вычисления `{{wm_min_timestamp}}`. Должен содержать колонку `wm_min_timestamp` типа `TIMESTAMP`. Заполняется в диалекте Trino. Допускается `default` | `TRINO` |
| `select_wm_max_id_sql` | `text` | `NULL` | SQL-запрос для вычисления `{{wm_max_id}}`. Должен содержать колонку `wm_max_id` типа `INT8`. Заполняется в диалекте Trino. Допускается `default` | `TRINO` |
| `select_wm_min_id_sql` | `text` | `NULL` | SQL-запрос для вычисления `{{wm_min_id}}`. Должен содержать колонку `wm_min_id` типа `INT8`. Заполняется в диалекте Trino. Допускается `default` | `TRINO` |
| `select_wm_target_timestamp_sql` | `text` | `NULL` | SQL-запрос для вычисления нового значения WM. Должен содержать колонку `wm_target_timestamp` типа `TIMESTAMP`. Заполняется в диалекте Trino | `TRINO` |
| `select_wm_target_id_sql` | `text` | `NULL` | SQL-запрос для вычисления нового значения WM. Должен содержать колонку `wm_target_id` типа `INT8`. Заполняется в диалекте Trino | `TRINO` |
| `schedule_cron` | `text` | `NOT NULL` | Расписание запуска в формате crontab без секунд | — |
| `partitions_count` | `int` | `NOT NULL` | Количество партиций по RKH в ICEBERG | — |
| `comment` | `text` | `NULL` | Описание таблицы | — |
| `export_ahd_gp` | `text` | `NULL` | Признак выгрузки среза в GP. На текущий момент доступен только `latest` | — |
| `created_at` | `timestamp` | `NOT NULL` | Дата создания записи (`default now()`) | — |
| `enabled_flag` | `bool` | `NOT NULL` | Признак активности записи | — |

> \* Все имена таблиц, схем и столбцов в диалекте TRINO пишутся в нижнем регистре, так как TRINO не чувствителен к нему.

---

## 2. `meta_schema.ods_load_settings_columns`

Определяет маппинг колонок источника на колонки ODS.

| Колонка | Тип | Nullable | Описание |
| :--- | :--- | :--- | :--- |
| `ods_load_settings_columns_id` | `bigserial` | `NOT NULL` | Инкремент |
| `connector_name` | `text` | `NOT NULL` | Имя коннектора (дублируется для удобства) |
| `ods_settings_uuid` | `uuid` | `NOT NULL` | Ссылка на `ods_load_settings` |
| `ods_column_name` | `text` | `NOT NULL` | Имя колонки в ODS-таблице |
| `ods_column_type` | `text` | `NOT NULL` | Тип колонки в диалекте Trino |
| `connector_mapping_sql` | `text` | `NOT NULL` | SQL-выражение в диалекте TRINO для извлечения данных из источника |
| `rkh_flag` | `bool` | `NOT NULL` | Колонка входит в состав ключа строки (`rkh`) |
| `comment` | `text` | `NULL` | Описание колонки |
| `created_at` | `timestamp` | `NOT NULL` | Дата создания записи (`default now()`) |
| `enabled_flag` | `bool` | `NOT NULL` | Признак активности записи |

> **Важно:** для таблиц с историей (с `rkh`) хотя бы одна колонка должна иметь `rkh_flag = true`.

---

## 3. `meta_schema.ods_load_session`

Журнал ODS-сессий загрузки.

| Колонка | Тип | Описание |
| :--- | :--- | :--- |
| `ods_load_session_id` | `bigint` | Уникальный идентификатор сессии (генерируется автоматически) |
| `session_start` | `timestamp(6)` | Время начала сессии загрузки в ODS |
| `session_end` | `timestamp(6)` | Время окончания сессии (`NULL`, если сессия не завершена) |
| `session_failed` | `bool` | `true` — сессия завершилась с ошибкой; `false` — сессия завершилась успешно; `null` — завершения сессии не было |
| `ods_settings_uuid` | `uuid` | Ссылка на настроечные таблицы (`ods_load_settings`) |

---

## 4. `meta_schema.ods_load_session_logs`

Детальные логи по каждой таске внутри сессии.

| Колонка | Тип | Описание |
| :--- | :--- | :--- |
| `ods_load_session_id` | `bigint` | Ссылка на сессию (`ods_load_session`) |
| `ods_table_schema` | `text` | Схема таблицы |
| `ods_table_name` | `text` | Имя таблицы |
| `code` | `text` | Код события  `start`-начало загрузки, `insert ods`-данные загружены в ODS ICEBERG, `export s3`-данные выгружены в S3 для обмена с GP, `error` - загрука упала |
| `message` | `text` | Текстовое описание |
| `row_count` | `bigint` | Количество обработанных строк, есть не у всех шагов  |
| `duration_sec` | `numeric` | Длительность выполнения, есть не у всех шагов |
| `params` | `jsonb` | JSON с параметрами текущего шага, есть не у всех шагов  |
| `run_id`, `task_id`, `map_index` | `text` | Контекст Airflow (в таблице представлены отдельными `text`-колонками контекста запуска) |

---

## 5. `meta_schema.watermarks`

Хранит текущие значения водяных меток (WM) для каждой таблицы.

| Колонка | Тип | Описание |
| :--- | :--- | :--- |
| `source_name` | `text` | Имя коннектора |
| `layer_name` | `text` | В каком слое используется WM (`ods`/`stage`) |
| `settings_uuid` | `uuid` | Ссылка на `ods_settings_uuid` |
| `wm_last_timestamp` | `timestamp(3)` | Последняя временная WM. **Точность до миллисекунд** |
| `wm_last_id` | `bigint` | Последняя числовая WM |
| `last_load_session` | `bigint` | `ods_load_session_id` последней успешной загрузки |

---

## 6. Механизм Watermarks (водяные метки)

### Что такое Watermark и как он работает
**Watermark (водяная метка, WM)** — это механизм, позволяющий загружать из источника только новые или измененные данные (инкремент). Это «закладка», которая указывает, на каком месте (по времени или ID) фреймворк остановился в прошлый раз.

Жизненный цикл WM в DAG `ods_main` состоит из 3 этапов:
1. **Вычисление границ (`task_calc_var_before`)**: фреймворк понимает, с какого момента (`min`) и до какого (`max`) нужно прочитать данные.
2. **Фильтрация (`task_insert_stg_ods`)**: полученные значения подставляются в SQL-условие `watermark_clause_trino`, и Trino забирает только дельту.
3. **Сдвиг метки (`task_close_ods_load_session_and_update_wm`)**: после успешной загрузки фреймворк вычисляет новое значение (`target`) и сохраняет его в БД для следующего запуска.

### Справочник параметров в YAML (секция `watermark`)

В YAML-файле настройка WM происходит через 6 параметров, каждый из которых содержит SQL-запрос:

| Параметр в YAML | Назначение | Что должен возвращать SQL | Подстановка значений, если скрипт вернул `NULL` |
| :--- | :--- | :--- | :--- |
| `select_wm_min_timestamp_sql` | Получает нижнее значение временной WM | Одно значение `timestamp` | `1970-01-01 00:00:00` |
| `select_wm_max_timestamp_sql` | Получает верхнее значение временной WM | Одно значение `timestamp` | `NOW()` |
| `select_wm_min_id_sql` | Получает нижнее значение числовой WM | Одно значение `bigint` | `0` |
| `select_wm_max_id_sql` | Получает верхнее значение числовой WM | Одно значение `bigint` | `9223372036854775807` |
| `select_wm_target_timestamp_sql` | Вычисляет новое значение временной WM для сохранения | Одно значение `timestamp` | — |
| `select_wm_target_id_sql` | Вычисляет новое значение числовой WM для сохранения | Одно значение `bigint` | — |
