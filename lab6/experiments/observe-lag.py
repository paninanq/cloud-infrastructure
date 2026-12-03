"""Нагрузка и чтения после подтверждённых записей; используется только stdlib."""

import argparse
import json
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen


def call(base, path, payload=None):
    body = None if payload is None else json.dumps(payload).encode()
    req = Request(base + path, data=body, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=120) as response:
        return json.load(response)


def observe(base, count, probes):
    load = {}

    def write_load():
        try:
            load.update(call(base, '/api/load', {'count': count}))
        except Exception as error:
            load['error'] = str(error)

    started = time.monotonic()
    worker = threading.Thread(target=write_load)
    worker.start()
    results = []
    try:
        for index in range(probes):
            write = call(base, '/api/requests', {'issue': f'Lag probe {index}'})
            acknowledged_at = time.monotonic()
            record = write['last_record']
            read = call(base, '/api/requests')
            rows = read['records']
            visible = any(row['id'] == record['id'] for row in rows)
            # Не считаем лагом запись, уже вытесненную из последних 100 заявок.
            in_window = len(rows) < read['limit'] or (
                datetime.fromisoformat(rows[-1]['created_at'])
                <= datetime.fromisoformat(record['created_at'])
            )
            results.append({
                'id': record['id'], 'visible': visible,
                'pagination_excluded': not visible and not in_window,
                'read_node': read['source']['node'],
                'read_completed_after_ack_ms': round((time.monotonic() - acknowledged_at) * 1000, 2),
            })
    finally:
        worker.join(timeout=125)
    if worker.is_alive():
        raise RuntimeError('Не дождались завершения нагрузки.')
    if 'error' in load:
        raise RuntimeError(f"Нагрузка завершилась ошибкой: {load['error']}")
    if load.get('confirmed') != count:
        raise RuntimeError(f'Нагрузка подтверждена не полностью: {load}')
    return {
        'url': base, 'load_count': count, 'probe_count': probes,
        'stale_reads': sum(not row['visible'] and not row['pagination_excluded'] for row in results),
        'elapsed_seconds': round(time.monotonic() - started, 3), 'probes': results,
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True)
    parser.add_argument('--count', type=int, default=1000)
    parser.add_argument('--probes', type=int, default=20)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.count <= 10000 or not 1 <= args.probes <= 100:
        parser.error('count: 1..10000, probes: 1..100')
    result = observe(args.url, args.count, args.probes)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({key: value for key, value in result.items() if key != 'probes'}, ensure_ascii=False))
