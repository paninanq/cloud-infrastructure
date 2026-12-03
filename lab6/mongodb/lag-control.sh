#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

configure() {
    local action=$1
    docker compose -f compose.yaml exec -T -e "LAG_ACTION=$action" mongo1 \
        mongosh 'mongodb://mongo1:27017,mongo2:27017,mongo3:27017/admin?replicaSet=rs0&serverSelectionTimeoutMS=10000' \
        --quiet --eval "$(<lag-control.js)"
}

case "${1:-status}" in
    enable)
        configure enable
        if ! docker compose -f compose.yaml -f compose.lag.yaml up -d \
            --no-deps --wait --wait-timeout 60 app; then
            echo 'Переключение сервиса не удалось; восстанавливаем настройки.' >&2
            configure disable
            docker compose -f compose.yaml up -d --no-deps --wait --wait-timeout 60 app
            exit 1
        fi
        echo 'Чтение сервиса направлено на mongo3 с задержкой 30 с.'
        echo 'Перезагрузи страницу localhost:8007 и создай НОВЫЕ записи.'
        echo 'После опыта выполни: bash lag-control.sh disable'
        ;;
    disable)
        configure disable
        docker compose -f compose.yaml up -d --no-deps --wait --wait-timeout 60 app
        echo 'Обычный выбор SECONDARY восстановлен. Дождись, пока mongo3 догонит PRIMARY.'
        ;;
    status)
        configure status
        ;;
    *)
        echo 'Использование: bash lag-control.sh [enable|status|disable]' >&2
        exit 2
        ;;
esac
