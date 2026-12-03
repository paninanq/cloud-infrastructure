#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

source ./roles.sh
detect_pg_roles
echo "Роли узлов: PRIMARY=$WRITER_SERVICE, STANDBY=$READER_SERVICE."
pg_sql "$WRITER_SERVICE" -c 'SELECT pg_is_in_recovery();'
pg_sql "$READER_SERVICE" -c 'SELECT pg_is_in_recovery();'

echo 'Соединение репликации: ожидаем state=streaming, sync_state=async.'
pg_sql "$WRITER_SERVICE" \
    -c 'SELECT application_name, state, sync_state FROM pg_stat_replication;'

record_id=$(pg_sql "$WRITER_SERVICE" -qAt \
    -c "INSERT INTO repair_requests (car_model, issue) VALUES ('Lada Vesta', 'Проверка репликации') RETURNING id;")
if ! [[ "$record_id" =~ ^[0-9]+$ ]]; then
    echo 'Не удалось получить ID новой заявки.' >&2
    exit 1
fi
echo "На $WRITER_SERVICE создана заявка id=$record_id. Проверяем её на $READER_SERVICE..."

# Асинхронная реплика не обязана показать запись немедленно.
for attempt in {1..30}; do
    found=$(pg_sql "$READER_SERVICE" -qAt -c "SELECT count(*) FROM repair_requests WHERE id = $record_id;")
    if [ "$found" = '1' ]; then
        pg_sql "$READER_SERVICE" \
            -c "SELECT * FROM repair_requests WHERE id = $record_id;"
        echo 'Запись прочитана с реплики.'
        exit 0
    fi
    sleep 1
done

echo 'Запись не появилась на standby за 30 проверок.' >&2
exit 1
