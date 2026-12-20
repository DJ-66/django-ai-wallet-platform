#!/bin/sh

SHUTDOWN_REQUESTED=0

request_shutdown() {
    SHUTDOWN_REQUESTED=1
}

trap request_shutdown TERM INT

check_shutdown() {
    if [ "$SHUTDOWN_REQUESTED" -eq 1 ]; then
        echo "auction_worker_graceful_shutdown"
        exit 0
    fi
}

run_task() {
    check_shutdown

    "$@" &
    TASK_PID=$!

    while true
    do
        wait "$TASK_PID"
        TASK_STATUS=$?

        if [ "$SHUTDOWN_REQUESTED" -eq 1 ]; then
            if kill -0 "$TASK_PID" 2>/dev/null; then
                continue
            fi

            check_shutdown
        fi

        return "$TASK_STATUS"
    done
}


REMINDER_COUNTER=0
PAYMENT_COUNTER=0
LOCALIZATION_COUNTER=0
BLIND_REPLENISH_INTERVAL=300
BLIND_REPLENISH_LAST=-300
FOUNDER_EXPIRY_INTERVAL=14400
FOUNDER_EXPIRY_LAST=-14400

while true
do
    run_task python manage.py process_auctions

    # Recover missing Blind Offers independently of
    # whether any Founder listings have just expired.
    # Check at startup and every five elapsed minutes.
    BLIND_NOW=""
    if read -r BLIND_UPTIME BLIND_IDLE < /proc/uptime; then
        BLIND_NOW=${BLIND_UPTIME%%.*}

        case "$BLIND_NOW" in
            ''|*[!0-9]*)
                echo "founder_blind_scheduler_invalid_clock" >&2
                ;;
            *)
                if [ "$((BLIND_NOW - BLIND_REPLENISH_LAST))" -ge "$BLIND_REPLENISH_INTERVAL" ]; then
                    BLIND_REPLENISH_LAST="$BLIND_NOW"

                    if ! run_task python manage.py replenish_founder_blind_offers; then
                        echo "founder_blind_replenishment_failed" >&2
                    fi
                fi
                ;;
        esac
    else
        echo "founder_blind_scheduler_clock_unavailable" >&2
    fi

    # Publish at most one due AI creator feed post per loop.
    # ScheduledPublication row locking makes concurrent claims safe.
    run_task python manage.py process_scheduled_publications

    # Independently expire credit-funded Founder reservations every 4 hours.
    case "$BLIND_NOW" in
        ''|*[!0-9]*) ;;
        *)
            if [ "$((BLIND_NOW - FOUNDER_EXPIRY_LAST))" -ge "$FOUNDER_EXPIRY_INTERVAL" ]; then
                FOUNDER_EXPIRY_LAST="$BLIND_NOW"

                if ! run_task python manage.py expire_founder_credit_reservations; then
                    echo "founder_reservation_expiration_failed" >&2
                fi
            fi
            ;;
    esac


    REMINDER_COUNTER=$((REMINDER_COUNTER + 1))
    PAYMENT_COUNTER=$((PAYMENT_COUNTER + 1))
    LOCALIZATION_COUNTER=$((LOCALIZATION_COUNTER + 1))

    # Fulfill settled payments approximately once per minute.
    if [ "$PAYMENT_COUNTER" -ge 6 ]; then
        run_task python manage.py fulfill_settled_payments

        # Prepare any newly-created economy asset delivery obligations.
        # External chain submission is handled separately; this currently
        # advances only pending -> prepared through the private adapter.
        run_task python manage.py process_pending_economy_deliveries

        # Advance at most one prepared Founder creator-coin
        # publication per minute. The Sui service remains
        # authoritative for PREPARE/SUBMIT safety gates.
        run_task python manage.py process_next_founder_coin_publication

        # Check whether a SunsetCam daily capture slot is due.
        # The command is idempotent through SunsetCamCapture.
        run_task python manage.py process_sunsetcam_capture

        # Queue eligible SunsetCam promotions after successful
        # camera captures. Scheduling is disabled by default.
        # A temporary scheduling failure must not stop the
        # remaining worker tasks.
        if ! run_task python manage.py process_sunsetcam_promotions; then
            echo "sunsetcam_promotions_scheduler_failed" >&2
        fi

        # Maintain one pending publication per AI creator.
        # The generator is idempotent while a creator already has
        # queued or publishing work.
        run_task python manage.py generate_ai_publications

        PAYMENT_COUNTER=0
    fi

    # Run reminders every 10 minutes if loop sleeps 10 seconds.
    if [ "$REMINDER_COUNTER" -ge 60 ]; then
        run_task python manage.py send_auction_reminders
        REMINDER_COUNTER=0
    fi

    # Audit at most 10 public posts approximately every 30 minutes.
    # Complete EN/ES/PT posts make no localization AI call; stale
    # source-copy rows are repaired conservatively.
    # Newest posts are processed first so fresh content does not
    # wait behind the historical localization backlog.
    if [ "$LOCALIZATION_COUNTER" -ge 180 ]; then
        run_task python manage.py localize_feed_posts --limit 10
        LOCALIZATION_COUNTER=0
    fi

    check_shutdown
    run_task sleep 10
done
