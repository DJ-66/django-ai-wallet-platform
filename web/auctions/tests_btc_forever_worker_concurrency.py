import io
import json

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.test import (
    SimpleTestCase,
    TransactionTestCase,
    override_settings,
)

from core.btc_forever_config import commercial_environment

from . import btc_forever_commercial_worker as worker
from . import btc_forever_worker_lock as lockmod

from .btc_forever_readonly_runtime import ReadOnlyRuntime

from .management.commands import (
    run_btc_forever_commercial as command,
)


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
    BTC_FOREVER_READONLY_RUNTIME_ENABLED=True,
    BTC_FOREVER_COMMERCIAL_RUNTIME_ENABLED=True,
    BTC_FOREVER_COMMERCIAL_WORKER_ENABLED=True,
    BTC_FOREVER_WORKER_SESSION_LOCK_ENABLED=True,
    BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=False,
)
class PostgreSQLCommercialConcurrencyTests(TransactionTestCase):

    def setUp(self):
        self.assertEqual(
            connections["default"].vendor,
            "postgresql",
        )

        self.runtime = Mock(spec=ReadOnlyRuntime)

        self.policy = worker.CommercialFundingPolicy(
            fee_sats=500,
            max_fee_sats=1000,
            max_fee_rate_sat_vb=10,
            min_input_confirmations=1,
            min_change_sats=1000,
        )

    def test_independent_physical_session_and_contention(self):
        def contender():
            separate = connections["default"].copy(
                alias="default"
            )

            try:
                with separate.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT
                            pg_backend_pid(),
                            pg_try_advisory_lock(%s, %s)
                        """,
                        [
                            lockmod.LOCK_NAMESPACE,
                            lockmod.LOCK_RESOURCE,
                        ],
                    )

                    return cursor.fetchone()

            finally:
                separate.close()

        with lockmod.commercial_batch_lock() as first:
            first.assert_held()

            with ThreadPoolExecutor(max_workers=1) as pool:
                pid, acquired = pool.submit(
                    contender
                ).result(timeout=10)

            self.assertNotEqual(pid, first.pid)
            self.assertIs(acquired, False)

            first.assert_held()

        with lockmod.commercial_batch_lock() as subsequent:
            subsequent.assert_held()

    def test_second_worker_refuses_without_waiting(self):
        def contender():
            with lockmod.commercial_batch_lock():
                return "unexpected"

        with lockmod.commercial_batch_lock():
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(contender)

                with self.assertRaises(
                    lockmod.CommercialBatchBusy
                ):
                    future.result(timeout=10)

    def test_exception_releases_lock(self):
        class SyntheticFailure(Exception):
            pass

        with self.assertRaises(SyntheticFailure):
            with lockmod.commercial_batch_lock():
                raise SyntheticFailure()

        with lockmod.commercial_batch_lock() as guard:
            guard.assert_held()

    def test_closed_session_detected_without_reacquisition(self):
        with self.assertRaises(
            lockmod.CommercialBatchLockError
        ):
            with lockmod.commercial_batch_lock() as guard:
                guard._database.close()
                guard.assert_held()

        with lockmod.commercial_batch_lock() as guard:
            guard.assert_held()

    def test_lifecycle_and_refresh_share_same_lock(self):
        with lockmod.commercial_batch_lock():
            with patch.object(
                worker, "select_due_orders"
            ) as selection:

                with self.assertRaises(
                    lockmod.CommercialBatchBusy
                ):
                    worker.run_due_batch(
                        execute=True,
                        runtime=self.runtime,
                        publisher_rpc=Mock(),
                        policy=self.policy,
                    )

                selection.assert_not_called()

            with self.assertRaises(
                lockmod.CommercialBatchBusy
            ):
                worker.refresh_visible_batch(
                    execute=True,
                    runtime=self.runtime,
                )

            self.runtime.refresh_due.assert_not_called()

    def test_dry_run_does_not_acquire_execution_lock(self):
        with lockmod.commercial_batch_lock():
            with patch.object(
                worker,
                "select_due_orders",
                return_value=[],
            ):
                result = worker.run_due_batch()

            self.assertEqual(
                result,
                {"mode": "dry_run", "orders": []},
            )

    def test_lock_gate_disabled_before_selection(self):
        with override_settings(
            BTC_FOREVER_WORKER_SESSION_LOCK_ENABLED=False
        ):
            with patch.object(
                worker, "select_due_orders"
            ) as selection:

                with self.assertRaises(
                    lockmod.CommercialBatchLockError
                ):
                    worker.run_due_batch(
                        execute=True,
                        runtime=self.runtime,
                        publisher_rpc=Mock(),
                        policy=self.policy,
                    )

                selection.assert_not_called()

    def test_batch_failure_releases_shared_lock(self):
        with patch.object(
            worker,
            "select_due_orders",
            return_value=[("synthetic-id", "paid")],
        ), patch.object(
            worker,
            "advance_order",
            side_effect=RuntimeError("synthetic"),
        ):
            result = worker.run_due_batch(
                execute=True,
                runtime=self.runtime,
                publisher_rpc=Mock(),
                policy=self.policy,
            )

        self.assertIs(result["stopped"], True)

        with lockmod.commercial_batch_lock() as guard:
            guard.assert_held()


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
    BTC_FOREVER_READONLY_RUNTIME_ENABLED=True,
    BTC_FOREVER_COMMERCIAL_RUNTIME_ENABLED=True,
    BTC_FOREVER_COMMERCIAL_WORKER_ENABLED=True,
    BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED=True,
    BTC_FOREVER_WORKER_SCHEDULE_ENABLED=False,
    BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED=False,
    BTC_FOREVER_CHECKOUT_ENABLED=False,
    BTC_FOREVER_PROVISIONING_TRUST_DIRECTORY="/synthetic/trust",
    BTC_FOREVER_PROVISIONING_BUNDLE_DIRECTORY="/synthetic/bundle",
    BTC_FOREVER_PROVISIONING_TRUST_GID=1000,
    BTC_FOREVER_PROVISIONING_BUNDLE_UID=1000,
    BTC_FOREVER_PROVISIONING_BUNDLE_GID=1000,
    BTC_FOREVER_SCHEDULED_BATCH_LIMIT=0,
)
class ScheduledCommercialCommandTests(SimpleTestCase):

    def setUp(self):
        self.out = io.StringIO()

        self.patch(
            worker.transaction,
            "get_connection",
            return_value=SimpleNamespace(
                in_atomic_block=False
            ),
        )

        self.provisioned = SimpleNamespace(
            runtime=object(),
            publisher_rpc=Mock(),
            policy=object(),
        )

        self.loader = self.patch(
            command,
            "build_file_provisioned_runtime",
            return_value=self.provisioned,
        )

        self.batch = self.patch(
            worker,
            "run_due_batch",
            return_value={
                "mode": "execute",
                "selected": 0,
                "stopped": False,
                "orders": [],
            },
        )

        self.refresh = self.patch(
            worker,
            "refresh_visible_batch",
            return_value=[],
        )

    def patch(self, obj, name, **kwargs):
        patcher = patch.object(obj, name, **kwargs)
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def invoke(self, *args):
        call_command(
            "run_btc_forever_commercial",
            *args,
            stdout=self.out,
        )

    def execute(self, *args):
        self.invoke(
            "--execute",
            "--confirm-execution",
            *args,
        )

    def test_environment_defaults_fail_closed(self):
        result = commercial_environment({})

        self.assertIs(
            result["BTC_FOREVER_WORKER_SESSION_LOCK_ENABLED"],
            False,
        )

        self.assertIs(
            result["BTC_FOREVER_WORKER_SCHEDULE_ENABLED"],
            False,
        )

        self.assertEqual(
            result["BTC_FOREVER_SCHEDULED_BATCH_LIMIT"],
            0,
        )

    def test_scheduler_gate_blocks_execution(self):
        with self.assertRaises(CommandError):
            self.execute("--scheduled")

        self.loader.assert_not_called()
        self.batch.assert_not_called()

    @override_settings(
        BTC_FOREVER_WORKER_SCHEDULE_ENABLED=True
    )
    def test_missing_scheduled_batch_cap_rejected(self):
        with self.assertRaises(CommandError):
            self.execute("--scheduled", "--limit", "1")

        self.loader.assert_not_called()

    @override_settings(
        BTC_FOREVER_WORKER_SCHEDULE_ENABLED=True,
        BTC_FOREVER_SCHEDULED_BATCH_LIMIT=5,
    )
    def test_scheduled_limit_above_cap_rejected(self):
        with self.assertRaises(CommandError):
            self.execute("--scheduled", "--limit", "6")

        self.loader.assert_not_called()
        self.batch.assert_not_called()

    @override_settings(
        BTC_FOREVER_WORKER_SCHEDULE_ENABLED=True,
        BTC_FOREVER_SCHEDULED_BATCH_LIMIT=5,
    )
    def test_explicit_scheduled_execution_delegates_once(self):
        self.execute("--scheduled", "--limit", "5")

        self.loader.assert_called_once()
        self.batch.assert_called_once_with(
            limit=5,
            execute=True,
            runtime=self.provisioned.runtime,
            publisher_rpc=self.provisioned.publisher_rpc,
            policy=self.provisioned.policy,
        )

    def test_scheduled_dry_run_never_loads_provisioning(self):
        self.batch.return_value = {
            "mode": "dry_run",
            "orders": [],
        }

        self.invoke("--scheduled")

        self.loader.assert_not_called()

        self.batch.assert_called_once_with(
            limit=10,
            execute=False,
        )

    def test_refresh_execution_independently_disabled(self):
        with self.assertRaises(CommandError):
            self.execute("--refresh-visible")

        self.loader.assert_not_called()
        self.refresh.assert_not_called()
        self.batch.assert_not_called()

    def test_refresh_dry_run_is_separate(self):
        self.refresh.return_value = {
            "mode": "dry_run",
            "limit": 3,
        }

        self.invoke(
            "--refresh-visible",
            "--limit",
            "3",
        )

        self.loader.assert_not_called()
        self.batch.assert_not_called()

        self.refresh.assert_called_once_with(
            limit=3,
            execute=False,
        )

    @override_settings(
        BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED=True
    )
    def test_refresh_execution_sanitizes_output(self):
        self.refresh.return_value = [
            {
                "publication_id": "private-synthetic",
                "result": "refreshed",
            }
        ]

        self.execute("--refresh-visible")

        self.loader.assert_called_once()

        self.refresh.assert_called_once_with(
            limit=10,
            execute=True,
            runtime=self.provisioned.runtime,
        )

        self.batch.assert_not_called()

        result = json.loads(self.out.getvalue())

        self.assertEqual(result["processed"], 1)
        self.assertEqual(
            result["outcomes"],
            {"refreshed": 1},
        )

        self.assertNotIn(
            "private-synthetic",
            self.out.getvalue(),
        )

    @override_settings(
        BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED=True
    )
    def test_refresh_failure_exits_nonzero_without_retry(self):
        self.refresh.return_value = [
            {
                "result": "failed",
                "error": "synthetic-sensitive-error",
            }
        ]

        with self.assertRaises(CommandError):
            self.execute("--refresh-visible")

        self.refresh.assert_called_once()

        self.assertNotIn(
            "synthetic-sensitive-error",
            self.out.getvalue(),
        )

    @override_settings(
        BTC_FOREVER_WORKER_SCHEDULE_ENABLED=True,
        BTC_FOREVER_SCHEDULED_BATCH_LIMIT=5,
        BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED=False,
    )
    def test_scheduler_cannot_bypass_refresh_gate(self):
        with self.assertRaises(CommandError):
            self.execute(
                "--scheduled",
                "--refresh-visible",
                "--limit",
                "5",
            )

        self.loader.assert_not_called()
        self.refresh.assert_not_called()
