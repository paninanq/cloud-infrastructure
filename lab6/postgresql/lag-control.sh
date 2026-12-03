#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

source ./roles.sh
detect_pg_roles
echo "PRIMARY=$WRITER_SERVICE, STANDBY=$READER_SERVICE"

status() {
    echo 'Primary: разница текущего WAL и последнего replay LSN из отчёта standby.'
    pg_sql "$WRITER_SERVICE" -c "SELECT application_name, state, sync_state,
        pg_current_wal_lsn() AS primary_lsn, replay_lsn,
        pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS replay_gap_bytes,
        replay_lag
        FROM pg_stat_replication;"
    echo 'Standby: полученный, но ещё не применённый WAL (локальные позиции).'
    pg_sql "$READER_SERVICE" -c "SELECT pg_get_wal_replay_pause_state() AS replay_state,
        pg_last_wal_receive_lsn() AS received_lsn,
        pg_last_wal_replay_lsn() AS applied_lsn,
        pg_wal_lsn_diff(pg_last_wal_receive_lsn(), pg_last_wal_replay_lsn())
            AS received_not_applied_bytes;"
}

case "${1:-status}" in
    pause)
        pg_sql "$READER_SERVICE" -c 'SELECT pg_wal_replay_pause();'
        # Запрос на паузу асинхронный; ждём фактической остановки replay.
        for attempt in {1..15}; do
            state=$(pg_sql "$READER_SERVICE" -Atc 'SELECT pg_get_wal_replay_pause_state();')
            if [ "$state" = 'paused' ]; then
                echo 'Replay приостановлен. Standby доступен для чтения старых данных.'
                echo 'После эксперимента обязательно выполни: bash lag-control.sh resume'
                exit 0
            fi
            sleep 1
        done
        # Не оставляем неожиданную отложенную паузу после неуспешного ожидания.
        pg_sql "$READER_SERVICE" -c 'SELECT pg_wal_replay_resume();'
        echo 'Не дождались состояния paused; запрос на паузу отменён.' >&2
        exit 1
        ;;
    resume)
        pg_sql "$READER_SERVICE" -c 'SELECT pg_wal_replay_resume();'
        echo 'Replay возобновлён. Реплика начнёт применять накопленный WAL.'
        ;;
    status)
        status
        ;;
    *)
        echo 'Использование: bash lag-control.sh [pause|status|resume]' >&2
        exit 2
        ;;
esac
