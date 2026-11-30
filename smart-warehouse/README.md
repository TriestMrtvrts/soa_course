# Smart Warehouse — Event-Driven State Management (Kafka + Cassandra)

Домашнее задание №6. Event-driven система управления складом: поток событий о
перемещениях товаров обрабатывается stateful-consumer'ом и материализуется в Cassandra.

```
WMS Producer ──▶ Kafka (warehouse-events) ──▶ Consumer Service ──▶ Cassandra (3 ноды, RF=3)
 (HTTP API)        + Schema Registry (Avro)         │   \──▶ warehouse-events-dlq (DLQ)
                                                    └──▶ /metrics ──▶ Prometheus ──▶ Grafana
```

Весь стек поднимается одной командой; миграции Cassandra применяются автоматически при
старте consumer'а (`CREATE ... IF NOT EXISTS`), схемы событий версионируются через Schema Registry.

## Быстрый старт

```bash
cd smart-warehouse
make up        # docker compose up --build -d
make ps        # дождаться healthy (Cassandra собирается нода-за-нодой, ~2-3 мин)
make e2e       # сценарии защиты 1-5, 7, 8 (кроме ручного сценария 6 с остановкой ноды)
```

| Сервис | URL |
|---|---|
| WMS Producer (Swagger) | http://localhost:8092/docs |
| Consumer API (health/metrics/read) | http://localhost:8093/docs |
| Schema Registry | http://localhost:8086/subjects |
| Prometheus | http://localhost:9090 |
| Grafana | http://localhost:3001 (`admin` / `admin`) |
| Cassandra (cqlsh) | `docker compose exec cassandra-1 cqlsh` |

Отправка события:

```bash
curl -X POST http://localhost:8092/events -H 'Content-Type: application/json' -d '{
  "event_type": "PRODUCT_RECEIVED", "product_id": "SKU-001", "zone_id": "ZONE-A", "quantity": 100
}'
curl http://localhost:8093/inventory/SKU-001        # остатки по всем зонам + total
```

---

## Блок 1–4

### 1. Kafka consumer с осмысленной семантикой
Consumer group `warehouse-state-consumer`, `enable.auto.commit=false`. Offset
коммитится **после** успешной обработки и записи в Cassandra
([consumer.py](consumer-service/app/consumer.py) — `_handle` → `_commit`), поэтому при
рестарте обработка продолжается с последнего закоммиченного offset (at-least-once). В
логах фиксируется `event_id, event_type, partition, offset, result`.

### 2. Модель данных Cassandra ([cql/schema.cql](consumer-service/cql/schema.cql))
Таблицы спроектированы под запросы, денормализованы, без JOIN:

| Таблица | PK | Запрос |
|---|---|---|
| `inventory_by_product_zone` | `((product_id), zone_id)` | остаток товара в зоне (`product_id=? AND zone_id=?`) и по всем зонам (`product_id=?`) |
| `inventory_by_product` | `(product_id)` | агрегированный остаток товара |
| `inventory_by_zone` | `((zone_id), product_id)` | все товары в зоне (`zone_id=?`) |
| `orders` | `(order_id)` | статус и позиции заказа |
| `processed_events` | `(event_id)` | журнал идемпотентности |
| `event_history` | `((product_id), event_timestamp DESC, event_id)` | аудит |

Партиционирование по `product_id`/`zone_id` даёт равномерное распределение и
single-partition чтения; `last_event_ts` в `inventory_by_product_zone` — watermark для п.6.

### 3. Обработка событий с записью состояния
[processing.py](consumer-service/app/processing.py) детерминированно превращает событие в
набор дельт, [cassandra_store.py](consumer-service/app/cassandra_store.py) применяет их.
Правила — ровно как в задании (RECEIVED `+q`, SHIPPED `-q`, MOVED `-q`/`+q`,
RESERVED/RELEASED меняют available и reserved, INVENTORY_COUNTED ставит абсолют,
ORDER_CREATED резервирует позиции, ORDER_COMPLETED снимает резерв). Состояние живёт в
Cassandra → переживает рестарт.

### 4. Идемпотентность
Перед обработкой consumer проверяет `processed_events` по `event_id`; дубликат →
`DUPLICATE`, пропуск. Дубли из Kafka (at-least-once) не удваивают количество.

---

## Блок 5–7

### 5. Консистентность денормализованных таблиц
Одно событие обновляет `inventory_by_product_zone`, `inventory_by_zone`,
`inventory_by_product` (+ `event_history`, `orders`, `processed_events`) в **одном
Cassandra LOGGED BATCH** (`_write_batch`). Частичного обновления не бывает — batch
атомарен.

### 6. Обработка событий вне порядка
Подход — **timestamp с проверкой**. Для каждой затронутой `(product_id, zone_id)` хранится
`last_event_ts`. Событие применяется только если `event_timestamp >= last_event_ts` всех
затронутых сущностей; иначе — `STALE`, игнорируется (но offset коммитится). Пример из
задания (RECEIVED 12:00 → SHIPPED 12:05 → RECEIVED 12:02) даёт available=80.

### 7. Dead Letter Queue
Ошибка обработки не роняет цикл. Событие уходит в `warehouse-events-dlq` с полным
исходным событием, `error_code`, `error_reason`, `failed_at`, `kafka_metadata{partition,
offset}`. Гарантированный сценарий: `PRODUCT_SHIPPED` с `quantity=-5` →
`INVALID_QUANTITY` → DLQ. Валидация и бизнес-ошибки (в т.ч. `INSUFFICIENT_STOCK`,
`ORDER_NOT_FOUND`) → DLQ; инфраструктурные ошибки записи ретраятся (backoff) и лишь затем
уходят в DLQ. Посмотреть: `GET http://localhost:8093/dlq`.

---

## Блок 8–10

### 8. Cassandra 3-node cluster
Три ноды `cassandra-1/2/3` (`NetworkTopologyStrategy`, `datacenter1`, RF=3), bootstrap
по очереди через healthcheck-зависимости. Записи — **CL=QUORUM** (данные на большинстве
нод). **Чтения — тоже QUORUM**: consumer делает read-modify-write (читает текущие остатки,
прибавляет дельту), поэтому нужна строгая консистентность. `R=QUORUM + W=QUORUM`
(2+2 > 3) гарантирует чтение последней записи. CL настраивается через
`READ_CONSISTENCY`/`WRITE_CONSISTENCY`.

Отказоустойчивость (сценарий 6, вручную):
```bash
make nodetool      # 3 ноды UN
make kill-node     # docker stop cassandra-2
# отправить события -> обрабатываются без ошибок (QUORUM = 2/3)
make start-node    # нода возвращается
```
CL-демо: с одной убитой нодой `CL=ONE`/`QUORUM` работают, `CL=ALL` — падает.

### 9. Monitoring + Consumer Lag
Prometheus-endpoint `GET /metrics` на consumer'е:

| Метрика | Тип |
|---|---|
| `consumer_lag{topic,partition}` | Gauge (HEAD − позиция consumer) |
| `events_processed_total{event_type,result}` | Counter |
| `event_processing_duration_seconds` | Histogram |
| `cassandra_write_errors_total` | Counter |
| `events_dlq_total{error_code}` | Counter |

`GET /health` → 200 если consumer запущен и Cassandra доступна, иначе 503. Prometheus
скрейпит consumer, Grafana-дашборд **Warehouse Consumer**: lag по партициям, throughput
(events/sec), ошибки Cassandra (+ длительность обработки, DLQ). Алерт `HighConsumerLag`
(`max(consumer_lag) > 100`) в [alerts.yml](monitoring/prometheus/alerts.yml).

### 10. Schema Evolution
Subject `warehouse-events-value`, стратегия совместимости — **BACKWARD**. v1 →
[warehouse_event_v1.avsc](schemas/warehouse_event_v1.avsc); v2 добавляет
`supplier_id: ["null","string"] default null`
([warehouse_event_v2.avsc](schemas/warehouse_event_v2.avsc)). Producer сериализует v2,
если в запросе есть `supplier_id`, иначе v1 — обе версии попадают в один топик. Consumer
десериализует по writer-схеме каждого сообщения (`AvroDeserializer`), для v1 `supplier_id`
отсутствует → в Cassandra пишется `null`, для v2 — значение.

**Как добавить новую версию события:**
1. Скопировать `.avsc`, добавить поле с `default` (backward-compatible).
2. Отправить событие с этим полем — producer зарегистрирует новую версию в Schema Registry (проверка `backward`).
3. При необходимости `ALTER TABLE ... ADD <column>` в Cassandra.
4. В consumer прочитать поле через `event.get("<field>")` (для старых событий вернётся default).

---

## Структура
```
smart-warehouse/
├── docker-compose.yml          весь стек (Kafka, SR, 3× Cassandra, services, Prom, Grafana)
├── Makefile                    up / e2e / helpers сценария 6
├── schemas/                    Avro v1 и v2 (п.10)
├── wms-producer/               продюсер: HTTP API -> Kafka (v1/v2)
├── consumer-service/
│   ├── cql/schema.cql          модель данных Cassandra (п.2)
│   └── app/                    consumer, processing, cassandra_store, metrics, read API
├── monitoring/                 Prometheus (scrape+alerts) + Grafana (datasource+dashboard)
└── e2e/e2e_test.py             сценарии защиты 1-5, 7, 8
```

## Семантические решения (для защиты)
- **Партиционирование Kafka по `product_id`** — порядок событий одного товара сохранён в партиции; единственный consumer делает read-modify-write последовательно (без гонок).
- **Out-of-order = last-writer-wins по timestamp на сущность** — устойчиво к перестановке и дублям, старое состояние не затирается.
- **LOGGED BATCH** для атомарности денормализованных таблиц; **QUORUM/QUORUM** для строгой консистентности read-modify-write.
- **Идемпотентность** через `processed_events` + идемпотентный продюсер Kafka.
