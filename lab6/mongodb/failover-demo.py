"""Остановить текущий PRIMARY и наблюдать автоматический выбор нового."""

import argparse
import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path


DIRECTORY = Path(__file__).resolve().parent
SERVICES = ('mongo1', 'mongo2', 'mongo3')
COMPOSE = ['docker', 'compose', '-f', str(DIRECTORY / 'compose.yaml')]
SEEDS = ','.join(f'{service}:27017' for service in SERVICES)


def query(service, javascript, discover=False):
    uri = (
        f'mongodb://{SEEDS}/admin?replicaSet=rs0&serverSelectionTimeoutMS=5000'
        if discover else
        f'mongodb://{service}:27017/admin?directConnection=true&serverSelectionTimeoutMS=2000'
    )
    result = subprocess.run(
        [*COMPOSE, 'exec', '-T', service, 'mongosh', uri, '--quiet', '--eval', javascript],
        check=True, capture_output=True, text=True, timeout=10,
    )
    return json.loads(result.stdout)


def main(check_only):
    setup = query('mongo1', '''
      const s = rs.status();
      print(JSON.stringify({
        primary: s.members.find(m => m.stateStr === 'PRIMARY')?.name,
        members: s.members.map(m => ({name: m.name, state: m.stateStr, health: m.health})),
        config: rs.conf().members.map(m => ({
          host: m.host, priority: m.priority, hidden: m.hidden,
          delay: Number(m.secondaryDelaySecs)
        }))
      }));
    ''', discover=True)
    if len(setup['members']) != 3 or any(
        member['health'] != 1 or member['state'] not in {'PRIMARY', 'SECONDARY'}
        for member in setup['members']
    ):
        raise RuntimeError('Перед опытом все три узла должны работать в ролях PRIMARY/SECONDARY.')
    if any(member['hidden'] or member['delay'] != 0 or member['priority'] != 1 for member in setup['config']):
        raise RuntimeError('Сначала верни обычную конфигурацию узлов после опыта с lag.')
    old_host = setup['primary']
    if old_host not in {f'{service}:27017' for service in SERVICES}:
        raise RuntimeError(f'Неожиданное имя PRIMARY: {old_host}')
    old_service = old_host.split(':')[0]
    observer = next(service for service in SERVICES if service != old_service)
    print(json.dumps(setup, ensure_ascii=False, indent=2), flush=True)
    if check_only:
        print('Проверка готовности пройдена. Узлы не останавливались.')
        return

    began_at = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    print(f'Останавливаем {old_service}. Наблюдатель: {observer}.', flush=True)
    subprocess.run([*COMPOSE, 'stop', old_service], check=True, timeout=45)
    hello = 'const h=db.hello();print(JSON.stringify({primary:h.primary,writable:h.isWritablePrimary}));'
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            state = query(observer, hello)
            new_host = state.get('primary')
            if new_host and new_host != old_host and new_host in {f'{service}:27017' for service in SERVICES}:
                new_service = new_host.split(':')[0]
                if query(new_service, hello).get('writable'):
                    result = {
                        'old_primary': old_host, 'new_primary': new_host,
                        'stop_command_started_at_utc': began_at,
                        'new_primary_observed_at_utc': datetime.now(timezone.utc).isoformat(),
                        'seconds_from_stop_command_start': round(time.monotonic() - started, 3),
                        'measurement': 'Includes container stop and observer polling overhead; graceful shutdown not asserted',
                    }
                    output = DIRECTORY.parent / 'evidence' / 'mongodb-failover.json'
                    output.parent.mkdir(exist_ok=True)
                    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
                    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
                    print('Новый PRIMARY выбран. Проверь создание заявки и чтение на localhost:8007.')
                    print('Остановленный узел пока не запускай: сначала зафиксируй результат опыта.')
                    return
        except (subprocess.SubprocessError, json.JSONDecodeError):
            # В ходе выборов ответ или соединение могут временно отсутствовать.
            pass
        time.sleep(1)
    raise RuntimeError('За 60 секунд наблюдения новый PRIMARY не подтверждён. Проверь состояние оставшихся узлов.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='только проверить готовность, без остановки')
    arguments = parser.parse_args()
    main(arguments.check)
