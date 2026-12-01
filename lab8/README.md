# Лабораторная работа 8 — Elasticsearch и Kibana

## Часть 1. Запуск локального кластера

В Docker Compose запущены Elasticsearch и Kibana версии 8.19.24.

Запуск из папки `lab-8` и проверка контейнеров:

```bash
docker compose up -d
docker compose ps
```

Kibana доступна по адресу <http://localhost:5601>. Проверить состояние
кластера можно в терминале:

```bash
curl -s "http://localhost:9200/_cluster/health?pretty"
```

Или в Kibana → Dev Tools:

```http
GET _cluster/health
```

При проверке кластер вернул статус **green**, один узел и ноль
нераспределённых шардов. У созданных на тот момент служебных индексов
настроено ноль реплик, поэтому все требуемые шарды могут разместиться на
единственном узле. Статус green сам по себе не означает, что данные
защищены от потери этого узла.

![Статус кластера green до создания индекса с репликой](images/01-cluster-green.png)

Если индексу требуется реплика, на одном узле она не разместится рядом с
основным шардом и кластер станет **yellow**. Для размещения реплики и
возврата в green нужен ещё один подходящий узел данных. На учебном стенде
можно вместо этого установить число реплик в ноль, но тогда копии шарда на
другом узле не будет.

После создания индекса с одной репликой `unassigned_shards: 1`, а
`unassigned_primary_shards: 0`: основная копия доступна, реплика не размещена.

![Статус кластера yellow и нераспределённая реплика](images/03-cluster-yellow.png)

## Часть 2. Данные и индекс

Для системы «Почини.Онлайн» подготовлены 30 тестовых записей в
[`sample-logs.ndjson`](sample-logs.ndjson): по одному JSON-объекту на
строку. Записи одного сценария из разных сервисов объединены общим
`trace_id`; время указано в UTC.

В Dev Tools создан индекс `pochini-logs-000001` с одним основным шардом,
одной репликой и явным маппингом:


![Создание индекса с явным маппингом](images/02-index-mapping.png)

Для пакетной загрузки также подготовлен [`bulk-logs.ndjson`](bulk-logs.ndjson): в нём
перед каждой записью находится строка действия с постоянным ID документа.

После демонстрации yellow число реплик для этого индекса установлено в ноль:

```http
PUT pochini-logs-000001/_settings
{
  "index.number_of_replicas": 0
}
```

Кластер снова вернулся в green.

![Статус green после отключения реплик](images/04-cluster-green-after-replicas.png)

Затем из папки `lab-8` логи загружены через Bulk API:

```bash
curl -sS -X POST \
  "http://localhost:9200/pochini-logs-000001/_bulk?refresh=wait_for" \
  -H "Content-Type: application/x-ndjson" \
  --data-binary @bulk-logs.ndjson
```

Проверка `GET pochini-logs-000001/_count` вернула **30** документов.

![Проверка количества загруженных документов](images/05-log-count.png)

### Поиск по сообщениям и фильтрация ошибок

Полнотекстовый запрос нашёл сообщения, содержащие слово `provider`:

```http
GET pochini-logs-000001/_search
{
  "query": { "match": { "message": "provider" } }
}
```

![Полнотекстовый поиск по сообщениям](images/07-full-text-search.png)

Фильтр по точному значению `level` и временному диапазону вернул две
ошибки:

```http
GET pochini-logs-000001/_search
{
  "query": {
    "bool": {
      "filter": [
        { "term": { "level": "ERROR" } },
        {
          "range": {
            "timestamp": {
              "gte": "2026-12-01T10:09:00Z",
              "lt": "2026-12-01T10:13:00Z"
            }
          }
        }
      ]
    }
  }
}
```

![Фильтр ошибок по уровню и временному диапазону](images/06-error-range-search.png)

### Поиск по trace_id и агрегация

Для восстановления событий одного запроса использован точный поиск по
`trace_id` с сортировкой по времени:

```http
GET pochini-logs-000001/_search
{
  "query": { "term": { "trace_id": "73822c3d1394f7960881fdca5a8eda6d" } },
  "sort": [ { "timestamp": { "order": "asc" } } ]
}
```

![Поиск связанных событий по trace_id](images/08-trace-search.png)

Агрегация по уровню вернула **INFO: 20**, **WARN: 7**, **ERROR: 3**:

```http
GET pochini-logs-000001/_search
{
  "size": 0,
  "aggs": { "by_level": { "terms": { "field": "level" } } }
}
```

![Агрегация логов по уровню](images/09-level-aggregation.png)

В Kibana создан data view `Pochini logs time` для индексов `pochini-logs-*`
с полем времени `timestamp`. В Discover отображаются все 30 записей.

![Просмотр 30 записей в Kibana Discover](images/10-kibana-discover.png)

Построена столбчатая визуализация количества записей по `level`.

![Визуализация количества логов по уровню в Kibana](images/11-kibana-level-chart.png)

## Часть 3. ILM и rollover

Создана политика `pochini-logs-policy`:

```http
PUT _ilm/policy/pochini-logs-policy
{
  "policy": {
    "phases": {
      "hot": { "actions": { "rollover": { "max_docs": 30 } } },
      "delete": { "min_age": "1d", "actions": { "delete": {} } }
    }
  }
}
```

![Создание ILM-политики](images/12-ilm-policy.png)

Политика задаёт rollover при достижении 30 документов и удаление старого
индекса через сутки после rollover. Исходные тестовые записи сохранены в
`sample-logs.ndjson`.

Создан шаблон для новых индексов:

```http
PUT _index_template/pochini-logs-template
{
  "index_patterns": ["pochini-logs-*"],
  "template": {
    "settings": {
      "number_of_shards": 1,
      "number_of_replicas": 0,
      "index.lifecycle.name": "pochini-logs-policy",
      "index.lifecycle.rollover_alias": "pochini-logs"
    },
    "mappings": {
      "properties": {
        "timestamp": { "type": "date" },
        "level":     { "type": "keyword" },
        "service":   { "type": "keyword" },
        "message":   { "type": "text" },
        "trace_id":  { "type": "keyword" }
      }
    }
  }
}
```

![Шаблон новых индексов с настройками ILM](images/13-index-template.png)

Поскольку первый индекс был создан до шаблона, для него отдельно добавлен
alias для записи:

```http
POST _aliases
{
  "actions": [
    { "add": { "index": "pochini-logs-000001", "alias": "pochini-logs", "is_write_index": true } }
  ]
}
```

![Создание alias для записи](images/14-write-alias.png)

Затем к существующему индексу подключена политика:

```http
PUT pochini-logs-000001/_settings
{
  "index.lifecycle.name": "pochini-logs-policy",
  "index.lifecycle.rollover_alias": "pochini-logs"
}
```

![Подключение ILM-политики к существующему индексу](images/15-ilm-index-settings.png)

Запрос `GET pochini-logs-000001/_ilm/explain` подтвердил, что индекс
управляется политикой и находится на шаге `check-rollover-ready`.

После автоматического rollover проверены индексы и alias:

```http
GET _cat/indices/pochini-logs-*?v
GET _cat/aliases/pochini-logs?v
```

Индекс `pochini-logs-000001` содержит 30 исходных записей, а новый
`pochini-logs-000002` назначен индексом для записи через alias
`pochini-logs`. Проверен возврат стандартного интервала опроса ILM `10m`.

![Индексы после автоматического rollover](images/16-rollover-indices.png)

![Alias после переключения на новый индекс](images/17-rollover-alias.png)

Проверена запись документа через alias `pochini-logs`: ответ показал,
что документ создан в новом индексе `pochini-logs-000002`.

![Запись документа через alias в новый индекс](images/18-write-through-alias.png)

## Часть 4. Мониторинг

В Compose добавлен и запущен Elasticsearch exporter. Он обращается к API
Elasticsearch и отдаёт метрики на `http://localhost:9114/metrics`.
Prometheus настроен в [`monitoring/prometheus.yml`](monitoring/prometheus.yml)
для опроса экспортёра каждые 15 секунд.

Prometheus запущен командой `docker compose up -d prometheus`; цель
`elasticsearch` имеет состояние `UP`. Метрика состояния кластера доступна
через Prometheus. В Compose добавлена Grafana с постоянным томом для её
настроек и дашбордов. В Grafana добавлен источник Prometheus с адресом
`http://prometheus:9090`.

![Источник данных Prometheus в Grafana](images/19-grafana-datasource.png)

На дашборде создан график состояния кластера с запросом
`elasticsearch_cluster_health_status`: для текущего состояния green значение
равно 1.

![График состояния кластера в Grafana](images/20-grafana-cluster-health.png)

Добавлены панели свободного места и очереди записи:

```promql
100 * elasticsearch_filesystem_data_available_bytes / elasticsearch_filesystem_data_size_bytes
```

```promql
elasticsearch_thread_pool_queue_count{type="write"}
```

![Панели состояния кластера, диска и очереди записи](images/21-grafana-three-panels.png)

Для дополнительного контроля добавлены панели количества узлов и
использования JVM heap:

```promql
elasticsearch_cluster_health_number_of_nodes
```

```promql
100 * elasticsearch_jvm_memory_used_bytes{area="heap"} / elasticsearch_jvm_memory_max_bytes{area="heap"}
```

![Дашборд с метриками узлов и JVM](images/22-grafana-monitoring.png)

Скорость индексации за последние пять минут показана отдельной панелью:

```promql
rate(elasticsearch_indices_indexing_index_total[5m])
```

![Полный дашборд мониторинга Elasticsearch](images/23-grafana-complete.png)

Показатель учитывает операции индексирования узла в целом, включая
служебные индексы Kibana; он не измеряет отдельно поток Logstash.

Для алертов выбраны три показателя:

1. **Состояние кластера** — помогает заметить нераспределённые шарды и
   возможную недоступность данных. Для полной недоступности также нужно
   проверять успешность опроса: при недоступном Elasticsearch сама метрика
   состояния может отсутствовать.
2. **Свободное место на диске** — уменьшение запаса может привести к
   ограничениям размещения шардов и записи данных. В Docker Desktop место,
   видимое внутри VM, может отличаться от свободного места на диске Mac.
3. **Длина очереди записи** — длительный рост может указывать, что
   Elasticsearch не успевает обрабатывать поступающие запросы. Эта очередь
   относится к записям в Elasticsearch в целом, не только к логам.

Метрики JVM и узлов также полезны для дашборда. Logstash в текущем стенде
не запущен, поэтому показатели его входящего потока напрямую не собираются.
