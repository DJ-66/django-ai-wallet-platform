"""Operator-invoked, bounded commercial worker.

No scheduler, endpoint CLI arguments, credential discovery,
automatic retry or default financial execution.
"""

import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from auctions import btc_forever_commercial_worker as worker
from auctions.btc_forever_production_provisioning import (
    build_file_provisioned_runtime,
)


EXECUTION_GATE = "BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED"

SCHEDULER_GATE = "BTC_FOREVER_WORKER_SCHEDULE_ENABLED"

REFRESH_GATE = (
    "BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED"
)


def additional_execution_policy(*, limit, scheduled, refresh):
    if getattr(settings, EXECUTION_GATE, False) is not True:
        raise ValueError("Execution authorization disabled")

    if scheduled:
        if getattr(settings, SCHEDULER_GATE, False) is not True:
            raise ValueError("Scheduled execution disabled")

        cap = getattr(
            settings,
            "BTC_FOREVER_SCHEDULED_BATCH_LIMIT",
            0,
        )

        if (
            type(cap) is not int
            or not 1 <= limit <= cap <= worker.MAX_LIMIT
        ):
            raise ValueError("Invalid scheduled batch limit")

    if refresh and getattr(
        settings, REFRESH_GATE, False
    ) is not True:
        raise ValueError("Receipt refresh disabled")


def refresh_summary(result, *, limit, execute):
    if not execute:
        if result != {"mode": "dry_run", "limit": limit}:
            raise ValueError("Invalid receipt refresh plan")

        return {
            "mode": "dry_run",
            "operation": "refresh_visible",
            "limit": limit,
            "processed": 0,
            "stopped": False,
        }

    if type(result) is not list or len(result) > limit:
        raise ValueError("Invalid receipt refresh result")

    allowed = {"refreshed", "revoked", "skipped", "failed"}
    counts = {}

    for item in result:
        if type(item) is not dict:
            raise ValueError("Invalid receipt refresh item")

        outcome = item.get("result")

        if type(outcome) is not str or outcome not in allowed:
            raise ValueError("Invalid receipt refresh outcome")

        counts[outcome] = counts.get(outcome, 0) + 1

    return {
        "mode": "execute",
        "operation": "refresh_visible",
        "processed": len(result),
        "outcomes": counts,
        "failed": counts.get("failed", 0),
        "stopped": False,
    }


def provisioning_arguments():
    names = {
        "trust_directory":
            "BTC_FOREVER_PROVISIONING_TRUST_DIRECTORY",
        "bundle_directory":
            "BTC_FOREVER_PROVISIONING_BUNDLE_DIRECTORY",
        "trust_gid":
            "BTC_FOREVER_PROVISIONING_TRUST_GID",
        "bundle_uid":
            "BTC_FOREVER_PROVISIONING_BUNDLE_UID",
        "bundle_gid":
            "BTC_FOREVER_PROVISIONING_BUNDLE_GID",
    }

    values = {
        key: getattr(settings, name, None)
        for key, name in names.items()
    }

    for key in ("trust_directory", "bundle_directory"):
        value = values[key]

        if (
            type(value) is not str
            or not value
            or not value.startswith("/")
        ):
            raise ValueError("Invalid provisioning configuration")

    for key in ("trust_gid", "bundle_uid", "bundle_gid"):
        value = values[key]

        if (
            type(value) is not int
            or not 0 <= value <= 4294967294
        ):
            raise ValueError("Invalid provisioning ownership")

    return values


def sanitized_summary(result, *, limit, execute):
    """Return aggregate data only; never serialize raw worker results."""

    if type(result) is not dict:
        raise ValueError("Invalid worker summary")

    expected_mode = "execute" if execute else "dry_run"

    if result.get("mode") != expected_mode:
        raise ValueError("Invalid worker mode")

    orders = result.get("orders")

    if type(orders) is not list or len(orders) > limit:
        raise ValueError("Invalid worker result count")

    if not execute:
        return {
            "mode": "dry_run",
            "selected": len(orders),
            "processed": 0,
            "stopped": False,
        }

    selected = result.get("selected")
    stopped = result.get("stopped")

    if (
        type(selected) is not int
        or not len(orders) <= selected <= limit
        or type(stopped) is not bool
    ):
        raise ValueError("Invalid worker result")

    if not stopped and len(orders) != selected:
        raise ValueError("Incomplete worker result")

    if stopped and (
        not orders
        or type(orders[-1]) is not dict
        or orders[-1].get("action") != "failed"
    ):
        raise ValueError("Invalid stopped worker result")

    allowed = {
        "state_changed",
        "waiting",
        "awaiting_sui_verification",
        "payment_authorization_checked",
        "publication_prepared",
        "submission_checked",
        "receipt_checked",
        "failed",
    }

    actions = {}

    for order in orders:
        if type(order) is not dict:
            raise ValueError("Invalid worker order result")

        action = order.get("action")

        if type(action) is not str or action not in allowed:
            raise ValueError("Invalid worker action")

        actions[action] = actions.get(action, 0) + 1

    if actions.get("failed", 0) != (1 if stopped else 0):
        raise ValueError("Invalid worker failure count")

    return {
        "mode": "execute",
        "selected": selected,
        "processed": len(orders),
        "stopped": stopped,
        "actions": actions,
    }


class Command(BaseCommand):
    help = (
        "Plan or explicitly execute one bounded Bitcoin Forever "
        "commercial batch. Default: dry run."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=worker.DEFAULT_LIMIT,
        )

        parser.add_argument(
            "--execute",
            action="store_true",
            default=False,
        )

        parser.add_argument(
            "--confirm-execution",
            action="store_true",
            default=False,
        )

        parser.add_argument(
            "--scheduled",
            action="store_true",
            default=False,
        )

        parser.add_argument(
            "--refresh-visible",
            action="store_true",
            default=False,
        )

    def handle(self, *args, **options):
        limit = options.get("limit")
        execute = options.get("execute", False)
        confirmed = options.get("confirm_execution", False)
        scheduled = options.get("scheduled", False)
        refresh = options.get("refresh_visible", False)

        if (
            type(limit) is not int
            or not 1 <= limit <= worker.MAX_LIMIT
            or type(execute) is not bool
            or type(confirmed) is not bool
            or type(scheduled) is not bool
            or type(refresh) is not bool
        ):
            raise CommandError("Invalid commercial worker invocation")

        if execute != confirmed:
            raise CommandError(
                "Execution requires both explicit execution switches"
            )

        if execute and getattr(
            settings, EXECUTION_GATE, False
        ) is not True:
            raise CommandError(
                "Commercial command execution disabled"
            )

        try:
            # Existing worker/runtime gates must pass before any
            # disk provisioning or database selection.
            worker.validate_invocation(limit, execute)

            if execute:
                additional_execution_policy(
                    limit=limit,
                    scheduled=scheduled,
                    refresh=refresh,
                )

                prepared = build_file_provisioned_runtime(
                    **provisioning_arguments()
                )

                # Recheck independent command authorization after
                # provisioning and before delegating to the worker.
                if getattr(
                    settings, EXECUTION_GATE, False
                ) is not True:
                    raise ValueError("Execution authorization revoked")

                additional_execution_policy(
                    limit=limit,
                    scheduled=scheduled,
                    refresh=refresh,
                )

                if refresh:
                    result = worker.refresh_visible_batch(
                        limit=limit,
                        execute=True,
                        runtime=prepared.runtime,
                    )
                else:
                    result = worker.run_due_batch(
                        limit=limit,
                        execute=True,
                        runtime=prepared.runtime,
                        publisher_rpc=prepared.publisher_rpc,
                        policy=prepared.policy,
                    )

            else:
                # Dry run never loads production credentials.
                if refresh:
                    result = worker.refresh_visible_batch(
                        limit=limit,
                        execute=False,
                    )
                else:
                    result = worker.run_due_batch(
                        limit=limit,
                        execute=False,
                    )

            if refresh:
                summary = refresh_summary(
                    result,
                    limit=limit,
                    execute=execute,
                )
            else:
                summary = sanitized_summary(
                    result,
                    limit=limit,
                    execute=execute,
                )

        except Exception:
            raise CommandError(
                "Commercial worker rejected or failed; "
                "inspect authorized operational evidence"
            ) from None

        self.stdout.write(
            json.dumps(summary, sort_keys=True)
        )

        if summary["stopped"] or summary.get("failed", 0):
            raise CommandError(
                "Commercial batch failed or stopped; no automatic retry"
            )
