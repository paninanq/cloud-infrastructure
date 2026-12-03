#!/usr/bin/env bash
set -euo pipefail

# Новый named volume принадлежит root; саму БД запускаем от postgres.
if [ "$(id -u)" = '0' ]; then
    mkdir -p "$PGDATA"
    chown postgres:postgres "$PGDATA"
    chmod 700 "$PGDATA"
    exec gosu postgres bash "$0" "$@"
fi

UPSTREAM_HOST=${UPSTREAM_HOST:-primary}
REPLICATION_SLOT=${REPLICATION_SLOT:-standby_slot}
REPLICA_NAME=${REPLICA_NAME:-standby}

if [ ! -s "$PGDATA/PG_VERSION" ]; then
    echo "Создаём начальную копию $UPSTREAM_HOST для реплики $REPLICA_NAME..."
    pg_basebackup \
        --dbname="host=$UPSTREAM_HOST port=5432 user=replicator password=$REPLICATION_PASSWORD application_name=$REPLICA_NAME connect_timeout=5" \
        --pgdata="$PGDATA" \
        --wal-method=stream \
        --slot="$REPLICATION_SLOT" \
        --write-recovery-conf \
        --progress
fi

# -R (--write-recovery-conf) создаёт standby.signal и primary_conninfo.
# При повторном запуске существующие данные сохраняем.
exec docker-entrypoint.sh "$@"
