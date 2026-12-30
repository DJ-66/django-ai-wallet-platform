"""Bounded Bitcoin Forever commercial worker.

No scheduler registration, public entry point, live transport
construction, credential discovery or automatic retry.

Execution requires independently trusted injected dependencies.
Default invocation is a non-mutating plan.
"""

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q

from .btc_forever_commercial_runtime import (
    CommercialFundingPolicy,
    advance_order,
    enabled as runtime_enabled,
)
from .btc_forever_publication_prepare import require
from .btc_forever_readonly_runtime import ReadOnlyRuntime
from .models import BTCForeverOrder
from .btc_forever_worker_lock import commercial_batch_lock


DEFAULT_LIMIT = 10
MAX_LIMIT = 20


def enabled():
    require(
        getattr(
            settings,
            "BTC_FOREVER_COMMERCIAL_WORKER_ENABLED",
            False,
        ) is True,
        "Commercial worker disabled",
    )

    runtime_enabled()


def validate_invocation(limit, execute):
    enabled()

    require(
        type(limit) is int and 1 <= limit <= MAX_LIMIT,
        "Invalid commercial worker batch limit",
    )

    require(
        type(execute) is bool,
        "Explicit worker execution mode required",
    )

    require(
        not transaction.get_connection().in_atomic_block,
        "Commercial worker requires outermost invocation",
    )


def select_due_orders(limit):
    """Select eligible lifecycle states, not previously hidden receipts."""

    eligible = (
        Q(
            status="payment_review",
            payment_method__in=("btc", "doge"),
        )
        | Q(
            status="paid",
            publication__isnull=True,
        )
        | Q(
            status__in=("prepared", "submitted"),
            publication__network="main",
            publication__status=F("status"),
        )
    )

    return list(
        BTCForeverOrder.objects.filter(
            eligible,
            payment_method__in=("btc", "doge", "sui"),
            payment_intent__isnull=False,
        ).order_by(
            "updated_at",
            "pk",
        ).values_list(
            "pk",
            "status",
        )[:limit]
    )


def run_due_batch(
    *,
    limit=DEFAULT_LIMIT,
    execute=False,
    runtime=None,
    publisher_rpc=None,
    policy=None,
):
    """Plan or execute one bounded batch.

    Each selected order is delegated at most once.

    An interrupted or failed stage stops the batch. Existing durable
    submission claims remain solely responsible for preventing resends.
    No automatic reactivation of private confirmed or reorg receipts.
    """

    validate_invocation(limit, execute)

    if execute:
        require(
            isinstance(runtime, ReadOnlyRuntime),
            "Trusted read-only runtime required",
        )

        require(
            callable(publisher_rpc),
            "Trusted publisher RPC required",
        )

        require(
            isinstance(policy, CommercialFundingPolicy),
            "Explicit funding policy required",
        )

        policy.validate()

        with commercial_batch_lock() as lock:
            return _run_selected_batch(
                limit=limit,
                execute=True,
                runtime=runtime,
                publisher_rpc=publisher_rpc,
                policy=policy,
                lock=lock,
            )

    return _run_selected_batch(
        limit=limit,
        execute=False,
        runtime=None,
        publisher_rpc=None,
        policy=None,
        lock=None,
    )


def _run_selected_batch(
    *,
    limit,
    execute,
    runtime,
    publisher_rpc,
    policy,
    lock,
):
    if execute:
        lock.assert_held()

    targets = select_due_orders(limit)

    results = []

    if not execute:
        return {
            "mode": "dry_run",
            "orders": [
                {
                    "order_id": str(order_id),
                    "state": state,
                }
                for order_id, state in targets
            ],
        }

    stopped = False

    for order_id, state in targets:
        result = {
            "order_id": str(order_id),
            "state": state,
        }

        try:
            lock.assert_held()
            enabled()

            outcome = advance_order(
                order_id=order_id,
                expected_status=state,
                runtime=runtime,
                publisher_rpc=publisher_rpc,
                policy=policy,
            )

            lock.assert_held()

        except Exception:
            # No exception details, RPC responses, credentials,
            # customer message content or signed bytes are exposed.
            result["action"] = "failed"
            results.append(result)
            stopped = True
            break

        result["action"] = outcome["action"]

        if "public" in outcome:
            result["public"] = outcome["public"] is True

        results.append(result)

    return {
        "mode": "execute",
        "selected": len(targets),
        "stopped": stopped,
        "orders": results,
    }


def refresh_visible_batch(
    *,
    limit=DEFAULT_LIMIT,
    execute=False,
    runtime=None,
):
    """Delegate existing visible-receipt refresh independently.

    The established automatic receipt refresh gate and version-bound
    visibility safeguards remain enforced by the read-only runtime.
    """

    validate_invocation(limit, execute)

    if not execute:
        return {
            "mode": "dry_run",
            "limit": limit,
        }

    require(
        isinstance(runtime, ReadOnlyRuntime),
        "Trusted read-only runtime required",
    )

    require(
        getattr(
            settings,
            "BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED",
            False,
        ) is True,
        "Automatic receipt refresh disabled",
    )

    with commercial_batch_lock() as lock:
        lock.assert_held()

        result = runtime.refresh_due(limit=limit)

        lock.assert_held()
        return result
