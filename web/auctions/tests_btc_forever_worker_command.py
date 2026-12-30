import io
import json

from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from core.btc_forever_config import commercial_environment

from .management.commands import (
    run_btc_forever_commercial as mod,
)


NAME = "run_btc_forever_commercial"

EXECUTE = (
    "--execute",
    "--confirm-execution",
)


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
    BTC_FOREVER_READONLY_RUNTIME_ENABLED=True,
    BTC_FOREVER_COMMERCIAL_RUNTIME_ENABLED=True,
    BTC_FOREVER_COMMERCIAL_WORKER_ENABLED=True,
    BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED=False,
    BTC_FOREVER_CHECKOUT_ENABLED=False,
    BTC_FOREVER_PROVISIONING_TRUST_DIRECTORY="/synthetic/trust",
    BTC_FOREVER_PROVISIONING_BUNDLE_DIRECTORY="/synthetic/bundle",
    BTC_FOREVER_PROVISIONING_TRUST_GID=1000,
    BTC_FOREVER_PROVISIONING_BUNDLE_UID=1000,
    BTC_FOREVER_PROVISIONING_BUNDLE_GID=1000,
)
class CommercialWorkerCommandTests(SimpleTestCase):

    def setUp(self):
        self.out = io.StringIO()

        self.connection = patch.object(
            mod.worker.transaction,
            "get_connection",
            return_value=SimpleNamespace(
                in_atomic_block=False
            ),
        )

        self.connection.start()
        self.addCleanup(self.connection.stop)

        loader = patch.object(
            mod,
            "build_file_provisioned_runtime",
        )

        self.loader = loader.start()
        self.addCleanup(loader.stop)

        self.provisioned = SimpleNamespace(
            runtime=object(),
            publisher_rpc=lambda *args: None,
            policy=object(),
        )

        self.loader.return_value = self.provisioned

        batch = patch.object(
            mod.worker,
            "run_due_batch",
        )

        self.batch = batch.start()
        self.addCleanup(batch.stop)

        self.batch.return_value = {
            "mode": "dry_run",
            "orders": [
                {
                    "order_id": "private-synthetic-id",
                    "state": "paid",
                }
            ],
        }

    def invoke(self, *args, **kwargs):
        call_command(
            NAME,
            *args,
            stdout=self.out,
            **kwargs,
        )

    def result(self):
        return json.loads(self.out.getvalue())

    def execution_result(self):
        self.batch.return_value = {
            "mode": "execute",
            "selected": 1,
            "stopped": False,
            "orders": [
                {
                    "order_id": "private-synthetic-id",
                    "state": "paid",
                    "action": "publication_prepared",
                    "sensitive": "never-print-this",
                }
            ],
        }

    def test_configuration_defaults_fail_closed(self):
        configured = commercial_environment({})

        self.assertIs(
            configured[mod.EXECUTION_GATE],
            False,
        )

        self.assertEqual(
            configured[
                "BTC_FOREVER_PROVISIONING_TRUST_DIRECTORY"
            ],
            "",
        )

        self.assertIsNone(
            configured[
                "BTC_FOREVER_PROVISIONING_TRUST_GID"
            ]
        )

    def test_config_accepts_explicit_zero_uid(self):
        configured = commercial_environment({
            "BTC_FOREVER_PROVISIONING_BUNDLE_UID": "0",
        })

        self.assertEqual(
            configured[
                "BTC_FOREVER_PROVISIONING_BUNDLE_UID"
            ],
            0,
        )

    def test_invalid_environment_ownership_rejected(self):
        for value in ("", "-1", "00", "1.0", "4294967295"):
            with self.subTest(value=value):
                configured = commercial_environment({
                    "BTC_FOREVER_PROVISIONING_BUNDLE_UID":
                        value,
                })

                self.assertIsNone(
                    configured[
                        "BTC_FOREVER_PROVISIONING_BUNDLE_UID"
                    ]
                )

    def test_default_is_dry_run_without_provisioning(self):
        self.invoke()

        self.loader.assert_not_called()

        self.batch.assert_called_once_with(
            limit=10,
            execute=False,
        )

        self.assertEqual(
            self.result(),
            {
                "mode": "dry_run",
                "selected": 1,
                "processed": 0,
                "stopped": False,
            },
        )

    def test_dry_run_hides_order_identity(self):
        self.invoke()

        self.assertNotIn(
            "private-synthetic-id",
            self.out.getvalue(),
        )

    def test_custom_bounded_dry_run(self):
        self.invoke("--limit", "20")

        self.batch.assert_called_once_with(
            limit=20,
            execute=False,
        )

        self.loader.assert_not_called()

    def test_invalid_batch_limits_rejected(self):
        for limit in ("0", "-1", "21", "1000"):
            with self.subTest(limit=limit):
                with self.assertRaises(CommandError):
                    self.invoke("--limit", limit)

        self.loader.assert_not_called()
        self.batch.assert_not_called()

    def test_execute_without_confirmation_rejected(self):
        with self.assertRaises(CommandError):
            self.invoke("--execute")

        self.loader.assert_not_called()
        self.batch.assert_not_called()

    def test_confirmation_without_execute_rejected(self):
        with self.assertRaises(CommandError):
            self.invoke("--confirm-execution")

        self.loader.assert_not_called()
        self.batch.assert_not_called()

    def test_independent_execution_gate_defaults_off(self):
        with self.assertRaises(CommandError):
            self.invoke(*EXECUTE)

        self.loader.assert_not_called()
        self.batch.assert_not_called()

    @override_settings(
        BTC_FOREVER_COMMERCIAL_WORKER_ENABLED=False
    )
    def test_existing_worker_gate_enforced(self):
        with self.assertRaises(CommandError):
            self.invoke()

        self.loader.assert_not_called()
        self.batch.assert_not_called()

    @override_settings(
        BTC_FOREVER_COMMERCIAL_RUNTIME_ENABLED=False
    )
    def test_existing_runtime_gate_enforced(self):
        with self.assertRaises(CommandError):
            self.invoke()

        self.loader.assert_not_called()
        self.batch.assert_not_called()

    @override_settings(
        BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED=True
    )
    def test_explicit_execution_delegates_exactly_once(self):
        self.execution_result()
        self.invoke(*EXECUTE)

        self.loader.assert_called_once_with(
            trust_directory="/synthetic/trust",
            bundle_directory="/synthetic/bundle",
            trust_gid=1000,
            bundle_uid=1000,
            bundle_gid=1000,
        )

        self.batch.assert_called_once_with(
            limit=10,
            execute=True,
            runtime=self.provisioned.runtime,
            publisher_rpc=self.provisioned.publisher_rpc,
            policy=self.provisioned.policy,
        )

        self.assertEqual(
            self.result()["actions"],
            {"publication_prepared": 1},
        )

        self.assertNotIn(
            "private-synthetic-id",
            self.out.getvalue(),
        )

        self.assertNotIn(
            "never-print-this",
            self.out.getvalue(),
        )

    @override_settings(
        BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED=True,
        BTC_FOREVER_PROVISIONING_BUNDLE_UID=None,
    )
    def test_missing_ownership_blocks_execution(self):
        with self.assertRaises(CommandError):
            self.invoke(*EXECUTE)

        self.loader.assert_not_called()
        self.batch.assert_not_called()

    @override_settings(
        BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED=True,
        BTC_FOREVER_PROVISIONING_TRUST_DIRECTORY="relative-path",
    )
    def test_relative_trust_path_blocks_execution(self):
        with self.assertRaises(CommandError):
            self.invoke(*EXECUTE)

        self.loader.assert_not_called()
        self.batch.assert_not_called()

    @override_settings(
        BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED=True
    )
    def test_failed_provisioning_blocks_worker(self):
        self.loader.side_effect = RuntimeError(
            "sensitive-provider-material"
        )

        with self.assertRaises(CommandError) as caught:
            self.invoke(*EXECUTE)

        self.assertNotIn(
            "sensitive-provider-material",
            str(caught.exception),
        )

        self.loader.assert_called_once()
        self.batch.assert_not_called()

    @override_settings(
        BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED=True
    )
    def test_revoked_provisioning_blocks_worker(self):
        self.loader.side_effect = RuntimeError(
            "synthetic-revoked-approval"
        )

        with self.assertRaises(CommandError):
            self.invoke(*EXECUTE)

        self.batch.assert_not_called()

    @override_settings(
        BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED=True
    )
    def test_execution_gate_rechecked_after_provisioning(self):
        from django.conf import settings

        def revoke(**kwargs):
            settings.BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED = False

            return self.provisioned

        self.loader.side_effect = revoke

        with self.assertRaises(CommandError):
            self.invoke(*EXECUTE)

        self.batch.assert_not_called()

    @override_settings(
        BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED=True
    )
    def test_stopped_batch_exits_nonzero_without_retry(self):
        self.batch.return_value = {
            "mode": "execute",
            "selected": 3,
            "stopped": True,
            "orders": [
                {
                    "order_id": "private-id",
                    "action": "failed",
                }
            ],
        }

        with self.assertRaises(CommandError):
            self.invoke(*EXECUTE)

        self.loader.assert_called_once()
        self.batch.assert_called_once()

        result = self.result()

        self.assertIs(result["stopped"], True)
        self.assertEqual(result["selected"], 3)
        self.assertEqual(result["processed"], 1)

    def test_malformed_worker_summary_rejected(self):
        self.batch.return_value = {
            "mode": "dry_run",
            "orders": "invalid",
        }

        with self.assertRaises(CommandError):
            self.invoke()

        self.batch.assert_called_once()

    def test_oversized_worker_summary_rejected(self):
        self.batch.return_value = {
            "mode": "dry_run",
            "orders": [{}] * 11,
        }

        with self.assertRaises(CommandError):
            self.invoke()

    @override_settings(
        BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED=True
    )
    def test_unknown_action_cannot_enter_output(self):
        self.execution_result()

        self.batch.return_value["orders"][0]["action"] = (
            "private-unknown-action"
        )

        with self.assertRaises(CommandError):
            self.invoke(*EXECUTE)

        self.assertNotIn(
            "private-unknown-action",
            self.out.getvalue(),
        )

    def test_nested_invocation_rejected_before_loading(self):
        mod.worker.transaction.get_connection.return_value = (
            SimpleNamespace(in_atomic_block=True)
        )

        with self.assertRaises(CommandError):
            self.invoke()

        self.loader.assert_not_called()
        self.batch.assert_not_called()

    def test_command_does_not_expose_endpoint_override(self):
        with self.assertRaises(CommandError):
            self.invoke("--endpoint", "synthetic")

        self.loader.assert_not_called()
        self.batch.assert_not_called()
