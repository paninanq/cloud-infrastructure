"""Сборка файлового Grafana-дашборда для части 6. Правила алертов не создаёт."""

import json
from pathlib import Path


SOURCE = {'type': 'prometheus', 'uid': 'lab6-prometheus'}
panels = []


def panel(title, expression, x, y, width, height, kind='timeseries', unit='short', legend='{{node}}', mappings=None, thresholds=None, description=''):
    stat = kind in {'stat', 'bargauge'}
    defaults = {
        'unit': unit, 'min': 0, 'color': {'mode': 'palette-classic'},
        'thresholds': {'mode': 'absolute', 'steps': thresholds or [
            {'color': 'green', 'value': None}, {'color': 'red', 'value': 30}
        ]},
        'mappings': mappings or [],
        'noValue': 'Нет данных',
    }
    if unit == 'percent':
        defaults['max'] = 100
    if kind == 'timeseries':
        defaults['custom'] = {
            'drawStyle': 'line', 'lineWidth': 2, 'fillOpacity': 12,
            'showPoints': 'never', 'spanNulls': False,
            'thresholdsStyle': {'mode': 'line'},
        }
        if unit == 's':
            defaults['custom']['axisSoftMax'] = 35
    else:
        defaults['color'] = {'mode': 'thresholds'}
    item = {
        'id': len(panels) + 1, 'title': title, 'description': description,
        'type': kind, 'datasource': SOURCE,
        'gridPos': {'x': x, 'y': y, 'w': width, 'h': height},
        'fieldConfig': {'defaults': defaults, 'overrides': []},
        'targets': [{
            'refId': 'A', 'expr': expression, 'legendFormat': legend,
            'datasource': SOURCE, 'instant': stat, 'range': not stat,
        }],
        'options': {
            'legend': {'displayMode': 'table', 'placement': 'bottom', 'calcs': ['lastNotNull', 'max']},
            'tooltip': {'mode': 'multi', 'sort': 'desc'},
        },
    }
    if stat:
        item['options'] = {
            'reduceOptions': {'calcs': ['lastNotNull'], 'fields': '', 'values': False},
            'orientation': 'horizontal', 'colorMode': 'background',
            'graphMode': 'none', 'textMode': 'value_and_name',
            'displayMode': 'gradient', 'showUnfilled': True,
        }
    panels.append(item)


def values(mapping):
    return [{'type': 'value', 'options': {
        str(number): {'text': label, 'color': color} for number, (label, color) in mapping.items()
    }}]


panels.append({
    'id': 1, 'title': 'Лаба 6 · репликация после восстановления', 'type': 'text',
    'gridPos': {'x': 0, 'y': 0, 'w': 24, 'h': 5},
    'options': {'mode': 'markdown', 'content': (
        '**Доступность · replication lag · диск.** Имена `primary` / `standby` — имена контейнеров; роли показаны отдельно. '
        'PostgreSQL: запись на `standby` (PRIMARY), чтение с `primary` (STANDBY). MongoDB: роли узлов определяет replica set.\n\n'
        '**Если подключённых standby — 0, реплика отсутствует.** '
        'Тогда график лага показывает «нет данных», а не нулевое отставание. '
        'Все тома сейчас лежат на общей файловой системе Docker VM: проценты диска могут совпадать.'
    )},
})
up_colors = [{'color': 'red', 'value': None}, {'color': 'green', 'value': 1}]
up_map = values({0: ('DOWN', 'red'), 1: ('UP', 'green')})
panel('PostgreSQL · доступность узлов', 'lab6:node_up{database="postgresql"}', 0, 4, 12, 5, 'stat', mappings=up_map, thresholds=up_colors)
panel('MongoDB · доступность узлов', 'lab6:node_up{database="mongodb"}', 12, 4, 12, 5, 'stat', mappings=up_map, thresholds=up_colors)
panel('PostgreSQL · роль узла', 'lab6_pg_status_in_recovery', 0, 9, 6, 4, 'stat', mappings=values({0: ('PRIMARY', 'blue'), 1: ('STANDBY', 'green')}))
panel('MongoDB · роль узла', 'lab6:mongodb_state', 6, 9, 6, 4, 'stat', mappings=values({1: ('PRIMARY', 'blue'), 2: ('SECONDARY', 'green')}))
panel('PG · подключённые standby', 'sum(lab6_pg_status_connected_replicas)', 12, 9, 6, 4, 'stat', legend='Standby', thresholds=up_colors)
panel('Диск Docker VM · занято', 'max(lab6:disk_used_percent)', 18, 9, 6, 4, 'stat', 'percent', legend='Общая ФС', thresholds=[{'color': 'green', 'value': None}, {'color': 'red', 'value': 80}])
panel('PostgreSQL · задержка применения WAL', 'max_over_time(lab6_pg_replication_replay_lag_seconds[30s])', 0, 13, 12, 7, unit='s', legend='{{node}} → {{application_name}}', description='Максимум за 30 с сохраняет короткие пики при отрисовке графика. Исходная метрика — replay_lag. При отсутствии standby нет ряда; это не нулевой lag.')
panel('MongoDB · отставание SECONDARY', 'max_over_time(lab6:mongodb_replication_lag_seconds[30s])', 12, 13, 12, 7, unit='s', description='Максимум за 30 с разницы lastAppliedWallTime PRIMARY и SECONDARY. Снимки узлов не атомарны; это не точная задержка каждой заявки.')
panel('Диск с данными · занятость файловой системы', 'lab6:disk_used_percent', 0, 20, 24, 6, 'bargauge', 'percent', legend='{{database}} / {{node}}', thresholds=[{'color': 'green', 'value': None}, {'color': 'red', 'value': 80}], description='100 × (1 − avail_bytes / size_bytes). Тома смонтированы только для чтения; измеряется общая ёмкость ФС, не размер каталога БД.')
panel('PostgreSQL · очередь WAL, байты', 'pg_stat_replication_pg_wal_lsn_diff', 0, 26, 12, 7, unit='bytes', legend='{{node}} → {{application_name}}', description='Отсутствие ряда при отсутствии подключённой standby не подменяется нулём.')
panel('Доступность узлов · история', 'lab6:node_up', 12, 26, 12, 7, legend='{{database}} / {{node}}', thresholds=up_colors)

for item in panels[1:]:
    item['gridPos']['y'] += 1

dashboard = {
    'uid': 'lab6-replication', 'title': 'Лаба 6 · PostgreSQL и MongoDB',
    'schemaVersion': 38, 'version': 1, 'editable': False,
    'tags': ['lab6', 'replication'], 'timezone': 'browser', 'refresh': '5s',
    'time': {'from': 'now-15m', 'to': 'now'}, 'graphTooltip': 1,
    'annotations': {'list': []}, 'panels': panels,
}
destination = Path(__file__).parent / 'grafana/provisioning/dashboards/replication.json'
destination.write_text(json.dumps(dashboard, ensure_ascii=False, indent=2) + '\n')
print(destination)
