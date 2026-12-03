#!/usr/bin/env bash
# Общие функции проверок. Этот файл подключается через source.

pg_sql() {
    local service=$1
    shift
    docker compose exec -T "$service" psql -U lab_admin -d repair_requests \
        -v ON_ERROR_STOP=1 "$@"
}

detect_pg_roles() {
    local first_role second_role
    first_role=$(pg_sql primary -Atc 'SELECT pg_is_in_recovery();')
    second_role=$(pg_sql standby -Atc 'SELECT pg_is_in_recovery();')
    if [ "$first_role" = 'f' ] && [ "$second_role" = 't' ]; then
        WRITER_SERVICE=primary
        READER_SERVICE=standby
    elif [ "$first_role" = 't' ] && [ "$second_role" = 'f' ]; then
        WRITER_SERVICE=standby
        READER_SERVICE=primary
    else
        echo 'Ожидалась пара из одного primary и одной standby; проверь роли узлов.' >&2
        return 1
    fi
}
