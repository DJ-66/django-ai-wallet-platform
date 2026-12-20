#!/bin/sh

set -eu

cd "$(dirname "$0")"

enabled="$(
    printf '%s' "${FANZ_AUTOPOST_PUBLIC_WORKER_ENABLED:-false}" \
    | tr '[:upper:]' '[:lower:]' \
    | sed 's/^[[:space:]]*//;s/[[:space:]]*$//'
)"

case "$enabled" in
    1|true|yes|on) ;;
    *)
        echo "public_autopost_worker=disabled"
        exit 0
        ;;
esac

interval="${FANZ_AUTOPOST_PUBLIC_POLL_SECONDS:-60}"
limit="${FANZ_AUTOPOST_PUBLIC_BATCH_LIMIT:-20}"

case "$interval" in
    ''|*[!0-9]*)
        echo "Invalid public worker polling interval" >&2
        exit 1
        ;;
esac

case "$limit" in
    ''|*[!0-9]*)
        echo "Invalid public worker batch limit" >&2
        exit 1
        ;;
esac

if ! [ "$interval" -ge 15 ] || ! [ "$interval" -le 3600 ]; then
    echo "Polling interval must be between 15 and 3600 seconds" >&2
    exit 1
fi

if ! [ "$limit" -ge 1 ] || ! [ "$limit" -le 100 ]; then
    echo "Batch limit must be between 1 and 100" >&2
    exit 1
fi

child=""

shutdown() {
    trap '' TERM INT

    if [ -n "$child" ]; then
        kill -TERM "$child" 2>/dev/null || true
        wait "$child" 2>/dev/null || true
    fi

    echo "public_autopost_worker=stopped"
    exit 0
}

trap shutdown TERM INT

export PYTHONUNBUFFERED=1

echo "public_autopost_worker=started poll_seconds=$interval batch_limit=$limit"

while :; do
    python manage.py process_public_autopost \
        --limit "$limit" &

    child=$!

    if wait "$child"; then
        :
    else
        echo "public_autopost_cycle=failed retry_scheduled=true" >&2
    fi

    child=""

    sleep "$interval" &

    child=$!

    wait "$child" || true

    child=""
done
