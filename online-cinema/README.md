# Online Cinema — Event Streaming + Analytics Pipeline

Домашнее задание №5. Pipeline обработки событий онлайн-кинотеатра:

```
Producer Service ──▶ Kafka (2 брокера, KRaft, RF=2) ──▶ ClickHouse
 (HTTP API +         + Schema Registry (Avro)          (Kafka Engine ─MV─▶ MergeTree)
  генератор)                                                    │
                                                                │ SELECT (uniq/avg/window)
                                                                ▼
                                              Aggregation Service ──UPSERT──▶ PostgreSQL
                                              (scheduler + HTTP)                 │
                                                                                 │ daily export
                             Grafana ◀── агрегаты из ClickHouse                  ▼
                             (datasource ClickHouse)                       MinIO (S3)
```

Весь стек поднимается одной командой. Миграции PostgreSQL применяются автоматически
(Flyway), схема ClickHouse — автоматически при первом старте, схема событий регистрируется
в Schema Registry продюсером при первой публикации.

## Быстрый старт

```bash
cd online-cinema
make up            # docker compose up --build -d, поднимает весь стек
make ps            # дождаться, пока все сервисы healthy (~1–2 мин на первый build)
make e2e           # сквозной тест: produce → ClickHouse → aggregate → PostgreSQL → S3
```

Полезные адреса:

| Сервис | URL |
|---|---|
| Producer API (Swagger) | http://localhost:8090/docs |
| Aggregation API (Swagger) | http://localhost:8091/docs |
| ClickHouse HTTP | http://localhost:8123 (`cinema` / `cinema`) |
| Grafana | http://localhost:3000 (`admin` / `admin`) |
| MinIO консоль | http://localhost:9003 (`minioadmin` / `minioadmin`) |
| Schema Registry | http://localhost:8085/subjects |

Демо вручную:

```bash
make seed                      # ~600 исторических сессий за 10 дней
make recompute DATE=2026-11-14 # пересчёт метрик за дату
make export    DATE=2026-11-14 # выгрузка агрегатов в S3
```

---

## Блок 1–4: инфраструктура и ingestion

### 1. Схема события (`schemas/movie_event.avsc`)

Схема описана в **Avro**. Все обязательные поля из задания плюс nullable
`progress_seconds` (`["null","int"]` — его нет у `LIKED`/`SEARCHED`). `event_type` и
`device_type` — Avro `enum`, `timestamp` — `long` с `logicalType: timestamp-millis`.

Схема **регистрируется в Schema Registry** продюсером (`auto.register.schemas=true`)
под subject `movie-events-value` — это создаёт версию 1. Повторные запуски с той же
схемой переиспользуют тот же schema id.

**Topic `movie-events`:** 3 партиции, `replication-factor=2`, `min.insync.replicas=1`
(создаётся контейнером `kafka-init`).

**Ключ партиционирования — `user_id`.** Обоснование: порядок событий одного
пользователя внутри сессии критичен (`VIEW_STARTED → PAUSED → RESUMED → FINISHED`,
растущий `progress_seconds`), а Kafka гарантирует порядок только внутри партиции.
Ключ `user_id` отправляет все события пользователя в одну партицию → порядок
сохранён. Вдобавок почти все метрики (DAU, retention, конверсия, сессии) считаются
по пользователю, так что такое распределение естественно.

### 2. Продюсер (`producer-service/`)

FastAPI-сервис с двумя функциями:

- **HTTP API** `POST /events` — принимает событие в JSON, валидирует (pydantic +
  Avro-сериализатор), публикует в Kafka, возвращает `event_id`. Невалидное событие →
  `422` с описанием ошибок.
- **Генератор** — реалистичные последовательности сессий (`VIEW_STARTED → пауза →
  продолжение → VIEW_FINISHED`, лайки, поиск; `progress_seconds` растёт). Непрерывный
  режим включается `GENERATOR_ENABLED=true`; исторический посев —
  `POST /generate/backfill?days=&sessions=` (нужен для retention/когорт).

Требования к Kafka-продюсеру (`app/producer.py`): валидация по схеме перед отправкой,
ключ `user_id`, `acks=all`, `enable.idempotence=true`, retry с экспоненциальным
backoff (librdkafka + внешний цикл), логирование публикации
(`event_id`, `event_type`, `timestamp`).

### 3. ClickHouse (`clickhouse/init/01_schema.sql`)

- `movie_events_kafka` — **Kafka Engine**, формат `AvroConfluent` с
  `format_avro_schema_registry_url` (ClickHouse сам тянет схему по id из каждого
  сообщения).
- `movie_events` — **MergeTree**, `PARTITION BY toYYYYMM(timestamp)`,
  `ORDER BY (event_date, event_type, user_id, timestamp)` — заточено под дневные
  аналитические запросы (фильтр по дате + типу, группировка по пользователю).
- `movie_events_mv` — **Materialized View**, перекладывающий каждую строку из Kafka в
  MergeTree.

### 4. Интеграционный тест (`e2e/e2e_test.py`)

`python3 e2e/e2e_test.py --quick` публикует событие через продюсер и ждёт его
появления в ClickHouse с проверкой полей. Идемпотентен (уникальные id на запуск),
запускается одной командой.

---

## Блок 5–7: агрегация и бизнес-метрики

### 5. Aggregation Service (`aggregation-service/`)

Отдельный контейнер, не связанный с продюсером. Читает raw-события **напрямую из
ClickHouse**, считает метрики и пишет в PostgreSQL.

- **Расписание:** APScheduler, интервал `AGG_INTERVAL_SECONDS` (настраивается). На
  каждом тике пересчитываются последние `AGG_LOOKBACK_DAYS` дней — это позволяет
  retention D1/D7 и когортам «дозаполняться» по мере прихода данных следующих дней.
- **Ручной запуск:** `POST /recompute/{date}`.
- **Логи цикла:** `recompute started` / `recompute finished` с
  `rows_processed` и `duration_ms`.

**Метрики** (`app/clickhouse_metrics.py`, используются `uniqExact`, `avg`,
`countIf`, оконная `row_number()` — не просто `count(*)`):

| Метрика | Запрос |
|---|---|
| DAU | `uniqExact(user_id)` за день |
| Среднее время просмотра | `avg(progress_seconds)` по `VIEW_FINISHED` |
| Топ фильмов | рейтинг по числу `VIEW_STARTED`, ранг через `row_number() OVER (...)` |
| Конверсия | `countIf(VIEW_FINISHED) / countIf(VIEW_STARTED)` |
| Retention D1/D7 | доля когорты (первая активность = день D), вернувшаяся на D+1 / D+7 |

Агрегаты **материализуются в ClickHouse** (`agg_daily_metrics`, `agg_top_movies`,
`agg_cohort_retention`, `agg_device_distribution`, движок `ReplacingMergeTree` —
пересчёт заменяет строку) — из них читает Grafana.

**Выгрузка в PostgreSQL** (`app/postgres_store.py`): схема `daily_metrics`
(дата, имя метрики, значение, время вычисления), `top_movies`, `cohort_retention`.
Запись **идемпотентна** — `INSERT … ON CONFLICT DO UPDATE` (повторный пересчёт за дату
обновляет значения, а не дублирует). Ошибки записи — retry с backoff + логирование.

---

## Блок 8–10: визуализация, экспорт, отказоустойчивость

### 6. Grafana (`grafana/`)

Datasource ClickHouse провижинится автоматически; дашборд **Online Cinema — Analytics**
читает агрегаты из п.5 (таблицы `agg_*`, не raw-события).

- **Retention Cohort Heatmap** — таблица «когорта × Day 0…Day 7» с цветовой заливкой
  ячеек по проценту возврата (`agg_cohort_retention`, пивот через `maxIf`).
- Доп. панели: DAU, конверсия, топ фильмов, распределение по устройствам, среднее
  время просмотра.

### 7. Экспорт в S3 (`aggregation-service/app/exporter.py`)

MinIO в docker-compose. Экспорт читает агрегаты за дату из PostgreSQL и кладёт JSON в
`s3://movie-analytics/daily/YYYY-MM-DD/aggregates.json` (все метрики за день + дата и
время вычисления). Запускается по расписанию (после пересчёта, `EXPORT_ON_SCHEDULE`) и
вручную `POST /export/{date}`. Повторный экспорт **перезаписывает** объект. Ошибки
PostgreSQL/S3 логируются, retry — на следующем запуске/попытке.

### 8. Отказоустойчивый Kafka

Кластер из **2 брокеров** в KRaft-режиме (без ZooKeeper), оба — broker+controller.
Topic `movie-events` создан с `replication.factor=2` и `min.insync.replicas=1`.
Поднят **Schema Registry**. Для всех компонентов настроены **health checks**
(Kafka, Schema Registry, ClickHouse, PostgreSQL, MinIO, оба сервиса, Grafana).

---

## Структура

```
online-cinema/
├── docker-compose.yml              весь стек, одной командой
├── Makefile                        up / seed / recompute / export / e2e
├── schemas/movie_event.avsc        Avro-схема события (п.1)
├── producer-service/               продюсер: HTTP API + генератор (п.2)
├── clickhouse/
│   ├── config.d/kafka.xml          librdkafka defaults (auto_offset_reset)
│   └── init/01_schema.sql          Kafka Engine + MergeTree + MV + agg-таблицы (п.3,5)
├── aggregation-service/            метрики ClickHouse → PostgreSQL, экспорт в S3 (п.5,7)
│   └── db/migration/V1__init_schema.sql   схема агрегатов (Flyway)
├── grafana/                        datasource + дашборд с retention heatmap (п.6)
└── e2e/e2e_test.py                 интеграционный + сквозной тест (п.4 и далее)
```

## Конфигурация (env, со значениями по умолчанию)

| Переменная | Назначение | Default |
|---|---|---|
| `GENERATOR_ENABLED` | непрерывный генератор продюсера | `true` |
| `GENERATOR_SESSIONS_PER_MINUTE` | темп генерации | `30` |
| `AGG_INTERVAL_SECONDS` | интервал пересчёта | `120` |
| `AGG_LOOKBACK_DAYS` | сколько последних дней пересчитывать | `10` |
| `EXPORT_ON_SCHEDULE` | экспорт в S3 после пересчёта | `true` |
