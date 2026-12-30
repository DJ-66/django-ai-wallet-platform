from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from django.test import SimpleTestCase, override_settings

from . import btc_forever_commercial_runtime as mod
from .btc_forever_readonly_runtime import ReadOnlyRuntime
from .btc_forever_publication_prepare import (
    PublicationPreparationError,
)


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_PUBLICATION_ENABLED=True,
    BTC_FOREVER_READONLY_RUNTIME_ENABLED=True,
    BTC_FOREVER_COMMERCIAL_RUNTIME_ENABLED=True,
    BTC_FOREVER_CHECKOUT_ENABLED=False,
)
class CommercialRuntimeTests(SimpleTestCase):

    def setUp(self):
        self.order = SimpleNamespace(
            pk=uuid4(),
            status="paid",
            payment_method="btc",
        )

        self.runtime = Mock(spec=ReadOnlyRuntime)
        self.runtime._expected_wallet = "synthetic-publisher"
        self.publisher = Mock()

        self.policy = mod.CommercialFundingPolicy(
            fee_sats=500,
            max_fee_sats=1000,
            max_fee_rate_sat_vb=10,
            min_input_confirmations=1,
            min_change_sats=1000,
        )

        self.lookup = self.mock(
            mod.BTCForeverOrder.objects,
            "get",
            return_value=self.order,
        )

        self.connection = self.mock(
            mod.transaction,
            "get_connection",
            return_value=SimpleNamespace(in_atomic_block=False),
        )

        self.approval = self.mock(mod, "assert_approved")

        self.fund = self.mock(
            mod,
            "fund_and_prepare_mainnet_publication",
        )

        self.submit = self.mock(
            mod,
            "submit_mainnet_publication",
        )

        self.release = self.mock(
            mod,
            "refresh_mainnet_public_release",
            return_value=True,
        )

        self.mock(
            mod,
            "public_receipt_policy",
            return_value=(2, 600),
        )

    def mock(self, obj, name, **kwargs):
        patcher = patch.object(obj, name, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def advance(self, **overrides):
        args = {
            "order_id": self.order.pk,
            "runtime": self.runtime,
            "publisher_rpc": self.publisher,
            "policy": self.policy,
        }
        args.update(overrides)
        return mod.advance_order(**args)

    def assert_no_publication(self):
        self.fund.assert_not_called()
        self.submit.assert_not_called()
        self.release.assert_not_called()
        self.publisher.assert_not_called()

    def test_disabled_gates_fail_closed(self):
        for flag in (
            "BTC_FOREVER_ENABLED",
            "BTC_FOREVER_PUBLICATION_ENABLED",
            "BTC_FOREVER_READONLY_RUNTIME_ENABLED",
            "BTC_FOREVER_COMMERCIAL_RUNTIME_ENABLED",
        ):
            with self.subTest(flag=flag):
                with override_settings(**{flag: False}):
                    with self.assertRaises(PublicationPreparationError):
                        self.advance()

        self.lookup.assert_not_called()
        self.runtime.authorize_reported_btcpay.assert_not_called()
        self.assert_no_publication()

    def test_nested_transaction_rejected(self):
        self.connection.return_value.in_atomic_block = True

        with self.assertRaises(PublicationPreparationError):
            self.advance()

        self.lookup.assert_not_called()
        self.assert_no_publication()

    def test_invalid_funding_policy_rejected(self):
        invalid = replace(self.policy, fee_sats=2000)

        with self.assertRaises(PublicationPreparationError):
            self.advance(policy=invalid)

        self.lookup.assert_not_called()
        self.assert_no_publication()

    def test_unpaid_orders_remain_waiting(self):
        for state in (
            "review",
            "rejected",
            "approved",
            "awaiting_payment",
        ):
            with self.subTest(state=state):
                self.order.status = state
                self.assertEqual(
                    self.advance(),
                    {"action": "waiting"},
                )

        self.approval.assert_not_called()
        self.runtime.authorize_reported_btcpay.assert_not_called()
        self.assert_no_publication()

    def test_btc_and_doge_payment_authorization(self):
        self.order.status = "payment_review"

        for rail in ("btc", "doge"):
            with self.subTest(rail=rail):
                self.order.payment_method = rail
                self.runtime.reset_mock()

                self.assertEqual(
                    self.advance(),
                    {"action": "payment_authorization_checked"},
                )

                self.runtime.authorize_reported_btcpay.assert_called_once_with(
                    order_id=self.order.pk,
                )

        self.assert_no_publication()

    def test_sui_requires_existing_wallet_verification(self):
        self.order.status = "payment_review"
        self.order.payment_method = "sui"

        self.assertEqual(
            self.advance(),
            {"action": "awaiting_sui_verification"},
        )

        self.runtime.authorize_reported_btcpay.assert_not_called()
        self.assert_no_publication()

    def test_paid_orders_prepare_only(self):
        for rail in ("btc", "doge", "sui"):
            with self.subTest(rail=rail):
                self.order.payment_method = rail
                self.fund.reset_mock()

                self.assertEqual(
                    self.advance(),
                    {"action": "publication_prepared"},
                )

                self.fund.assert_called_once_with(
                    order_id=self.order.pk,
                    rpc=self.publisher,
                    reverify_payment=self.runtime.reverify_payment,
                    expected_wallet="synthetic-publisher",
                    fee_sats=500,
                    max_fee_sats=1000,
                    max_fee_rate_sat_vb=10,
                    min_input_confirmations=1,
                    min_change_sats=1000,
                )

        self.submit.assert_not_called()
        self.release.assert_not_called()

    def test_prepared_order_delegates_submission_once(self):
        self.order.status = "prepared"

        self.assertEqual(
            self.advance(),
            {"action": "submission_checked"},
        )

        self.submit.assert_called_once_with(
            order_id=self.order.pk,
            rpc=self.publisher,
            reverify_payment=self.runtime.reverify_payment,
            expected_wallet="synthetic-publisher",
            max_fee_sats=1000,
            max_fee_rate_sat_vb=10,
            min_input_confirmations=1,
        )

        self.fund.assert_not_called()
        self.release.assert_not_called()
        self.publisher.assert_not_called()

    def test_receipt_release_uses_readonly_runtime(self):
        for state in ("submitted", "confirmed", "reorg"):
            for released in (True, False):
                with self.subTest(state=state, released=released):
                    self.order.status = state
                    self.release.reset_mock()
                    self.release.return_value = released

                    self.assertEqual(
                        self.advance(),
                        {
                            "action": "receipt_checked",
                            "public": released,
                        },
                    )

                    self.release.assert_called_once_with(
                        order_id=self.order.pk,
                        rpc=self.runtime.publisher_rpc,
                        reverify_payment=self.runtime.reverify_payment,
                        expected_wallet="synthetic-publisher",
                        min_confirmations=2,
                    )

        self.fund.assert_not_called()
        self.submit.assert_not_called()
        self.publisher.assert_not_called()

    def test_invalid_approval_stops_publication(self):
        self.approval.side_effect = ValueError("Invalid binding")

        with self.assertRaises(ValueError):
            self.advance()

        self.assert_no_publication()

    def test_submission_failure_never_retries_or_releases(self):
        self.order.status = "prepared"
        self.submit.side_effect = RuntimeError("Synthetic failure")

        with self.assertRaises(RuntimeError):
            self.advance()

        self.submit.assert_called_once()
        self.fund.assert_not_called()
        self.release.assert_not_called()
        self.publisher.assert_not_called()

    def test_invalid_state_rail_and_identity_rejected(self):
        self.order.status = "unexpected"

        with self.assertRaises(PublicationPreparationError):
            self.advance()

        self.order.status = "paid"
        self.order.payment_method = "invalid"

        with self.assertRaises(PublicationPreparationError):
            self.advance()

        with self.assertRaises(ValueError):
            self.advance(order_id="not-an-order-id")

        self.runtime.authorize_reported_btcpay.assert_not_called()
        self.assert_no_publication()


    def test_stale_worker_selection_cannot_reactivate_receipt(self):
        self.order.status = "confirmed"

        self.assertEqual(
            self.advance(expected_status="submitted"),
            {"action": "state_changed"},
        )

        self.approval.assert_not_called()
        self.assert_no_publication()
