from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

from django.db.models import F, Q
from django.test import SimpleTestCase, override_settings

from . import btc_forever_commercial_worker as mod
from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)
from .btc_forever_readonly_runtime import ReadOnlyRuntime


REAL_SELECT_DUE_ORDERS = mod.select_due_orders


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
    BTC_FOREVER_READONLY_RUNTIME_ENABLED=True,
    BTC_FOREVER_COMMERCIAL_RUNTIME_ENABLED=True,
    BTC_FOREVER_COMMERCIAL_WORKER_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=False,
    BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED=True,
)
class CommercialWorkerTests(SimpleTestCase):

    def setUp(self):
        self.ids = [uuid4(), uuid4()]

        self.targets = [
            (self.ids[0], "payment_review"),
            (self.ids[1], "paid"),
        ]

        self.runtime = Mock(spec=ReadOnlyRuntime)
        self.publisher = Mock()

        self.policy = mod.CommercialFundingPolicy(
            fee_sats=500,
            max_fee_sats=1000,
            max_fee_rate_sat_vb=10,
            min_input_confirmations=1,
            min_change_sats=1000,
        )

        self.connection = self.mock(
            mod.transaction,
            "get_connection",
            return_value=SimpleNamespace(in_atomic_block=False),
        )

        self.lock_guard = SimpleNamespace(
            assert_held=Mock(),
        )

        self.lock_context = MagicMock()

        self.lock_context.__enter__.return_value = (
            self.lock_guard
        )

        self.lock = self.mock(
            mod,
            "commercial_batch_lock",
            return_value=self.lock_context,
        )

        self.selection = self.mock(
            mod,
            "select_due_orders",
            return_value=self.targets,
        )

        self.advance = self.mock(
            mod,
            "advance_order",
            return_value={"action": "stage_checked"},
        )

    def mock(self, obj, name, **kwargs):
        patcher = patch.object(obj, name, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def execute(self, **overrides):
        options = {
            "execute": True,
            "runtime": self.runtime,
            "publisher_rpc": self.publisher,
            "policy": self.policy,
        }
        options.update(overrides)
        return mod.run_due_batch(**options)

    def test_disabled_gates_fail_before_selection(self):
        for flag in (
            "BTC_FOREVER_ENABLED",
            "BTC_FOREVER_PUBLICATION_ENABLED",
            "BTC_FOREVER_READONLY_RUNTIME_ENABLED",
            "BTC_FOREVER_COMMERCIAL_RUNTIME_ENABLED",
            "BTC_FOREVER_COMMERCIAL_WORKER_ENABLED",
        ):
            with self.subTest(flag=flag):
                with override_settings(**{flag: False}):
                    with self.assertRaises(PublicationPreparationError):
                        mod.run_due_batch()

        self.selection.assert_not_called()
        self.advance.assert_not_called()

    def test_default_dry_run_never_advances(self):
        result = mod.run_due_batch()

        self.assertEqual(result["mode"], "dry_run")

        self.assertEqual(
            result["orders"],
            [
                {
                    "order_id": str(order_id),
                    "state": state,
                }
                for order_id, state in self.targets
            ],
        )

        self.selection.assert_called_once_with(mod.DEFAULT_LIMIT)
        self.advance.assert_not_called()
        self.publisher.assert_not_called()

    def test_invalid_limits_and_execution_mode_rejected(self):
        for limit in (0, 21, True, "10", None):
            with self.subTest(limit=limit):
                with self.assertRaises(PublicationPreparationError):
                    mod.run_due_batch(limit=limit)

        with self.assertRaises(PublicationPreparationError):
            mod.run_due_batch(execute="true")

        self.selection.assert_not_called()
        self.advance.assert_not_called()

    def test_execution_requires_trusted_dependencies(self):
        with self.assertRaises(PublicationPreparationError):
            mod.run_due_batch(execute=True)

        with self.assertRaises(PublicationPreparationError):
            self.execute(publisher_rpc=None)

        with self.assertRaises(PublicationPreparationError):
            self.execute(policy=None)

        self.selection.assert_not_called()
        self.advance.assert_not_called()

    def test_due_selection_has_exact_safe_state_scope(self):
        query = MagicMock()

        lookup = self.mock(
            mod.BTCForeverOrder.objects,
            "filter",
            return_value=query,
        )

        values = query.order_by.return_value.values_list.return_value
        values.__getitem__.return_value = self.targets

        self.assertEqual(
            REAL_SELECT_DUE_ORDERS(2),
            self.targets,
        )

        expected = (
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

        lookup.assert_called_once_with(
            expected,
            payment_method__in=("btc", "doge", "sui"),
            payment_intent__isnull=False,
        )

        query.order_by.assert_called_once_with("updated_at", "pk")
        values.__getitem__.assert_called_once_with(slice(None, 2))

    def test_execute_delegates_once_per_selected_order(self):
        result = self.execute(limit=2)

        self.assertEqual(result["selected"], 2)
        self.assertFalse(result["stopped"])

        self.assertEqual(self.advance.call_count, 2)

        for call, (order_id, state) in zip(
            self.advance.call_args_list,
            self.targets,
        ):
            self.assertEqual(
                call.kwargs,
                {
                    "order_id": order_id,
                    "expected_status": state,
                    "runtime": self.runtime,
                    "publisher_rpc": self.publisher,
                    "policy": self.policy,
                },
            )

        self.publisher.assert_not_called()

    def test_failure_stops_batch_without_retry(self):
        self.advance.side_effect = RuntimeError(
            "private synthetic provider error"
        )

        result = self.execute()

        self.assertTrue(result["stopped"])
        self.assertEqual(len(result["orders"]), 1)
        self.assertEqual(result["orders"][0]["action"], "failed")
        self.assertNotIn("private synthetic", str(result))

        self.advance.assert_called_once()

    def test_emergency_gate_rechecked_between_orders(self):
        self.mock(
            mod,
            "enabled",
            side_effect=[
                None,
                None,
                PublicationPreparationError("Disabled"),
            ],
        )

        result = self.execute()

        self.assertTrue(result["stopped"])
        self.assertEqual(self.advance.call_count, 1)
        self.assertEqual(result["orders"][-1]["action"], "failed")

    def test_nested_transaction_rejected(self):
        self.connection.return_value.in_atomic_block = True

        with self.assertRaises(PublicationPreparationError):
            mod.run_due_batch()

        self.selection.assert_not_called()
        self.advance.assert_not_called()

    def test_visible_refresh_dry_run_is_nonmutating(self):
        self.assertEqual(
            mod.refresh_visible_batch(limit=3),
            {"mode": "dry_run", "limit": 3},
        )

        self.runtime.refresh_due.assert_not_called()

    def test_visible_refresh_delegates_existing_safe_service(self):
        self.runtime.refresh_due.return_value = [
            {"result": "refreshed"},
        ]

        result = mod.refresh_visible_batch(
            limit=3,
            execute=True,
            runtime=self.runtime,
        )

        self.assertEqual(result, [{"result": "refreshed"}])

        self.runtime.refresh_due.assert_called_once_with(limit=3)
        self.advance.assert_not_called()
