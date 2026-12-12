#!/bin/sh
set -eu

INTERVAL="${FANZ_PROFILE_LOCALIZATION_INTERVAL:-300}"
LIMIT="${FANZ_PROFILE_LOCALIZATION_BATCH:-2}"

case "$INTERVAL" in
    ''|*[!0-9]*) exit 2 ;;
esac

case "$LIMIT" in
    ''|*[!0-9]*) exit 2 ;;
esac

[ "$INTERVAL" -gt 0 ] || exit 2
[ "$LIMIT" -gt 0 ] || exit 2

child=""

shutdown() {
    if [ -n "$child" ]; then
        kill -TERM "$child" 2>/dev/null || true
        wait "$child" 2>/dev/null || true
    fi
    exit 0
}

trap shutdown TERM INT

echo "profile_localization_worker_started"
echo "interval=$INTERVAL batch=$LIMIT"

while true
do
    python manage.py localize_profiles --limit "$LIMIT" &
    child=$!

    if wait "$child"; then
        echo "profile_localization_batch_finished"
    else
        echo "profile_localization_batch_failed" >&2
    fi

    child=""

    sleep "$INTERVAL" &
    child=$!
    wait "$child"
    child=""
done
