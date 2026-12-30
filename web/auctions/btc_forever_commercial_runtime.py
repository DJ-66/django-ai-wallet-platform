"""Explicit server-side Bitcoin Forever lifecycle integration.

One order and one lifecycle stage per invocation.

No endpoint discovery, credentials, provider construction,
public route, scheduler, automatic retry or activation.
"""

from dataclasses import dataclass
from uuid import UUID

from django.conf import settings
from django.db import transaction

from .btc_forever_contract import PAYMENT_RAILS
from .btc_forever_mainnet_funding import (
    fund_and_prepare_mainnet_publication,
)
from .btc_forever_mainnet_submission import (
    submit_mainnet_publication,
)
from .btc_forever_mainnet_release import (
    refresh_mainnet_public_release,
)
from .btc_forever_publication_prepare import require
from .btc_forever_readonly_runtime import (
    ReadOnlyRuntime,
    _enabled as readonly_enabled,
)
from .btc_forever_services import assert_approved
from .btc_forever_wall import public_receipt_policy
from .models import BTCForeverOrder


@dataclass(frozen=True)
class CommercialFundingPolicy:
    fee_sats: int
    max_fee_sats: int
    max_fee_rate_sat_vb: int
    min_input_confirmations: int
    min_change_sats: int

    def validate(self):
        values = (
            self.fee_sats,
            self.max_fee_sats,
            self.max_fee_rate_sat_vb,
            self.min_input_confirmations,
            self.min_change_sats,
        )

        require(
            all(type(value) is int and value > 0 for value in values)
            and self.fee_sats <= self.max_fee_sats,
            "Invalid commercial funding policy",
        )


def enabled():
    for flag in (
        "BTC_FOREVER_ENABLED",
        "BTC_FOREVER_PUBLICATION_ENABLED",
        "BTC_FOREVER_COMMERCIAL_RUNTIME_ENABLED",
    ):
        require(
            getattr(settings, flag, False) is True,
            "Commercial runtime disabled",
        )

    readonly_enabled()


def advance_order(
    *,
    order_id,
    runtime,
    publisher_rpc,
    policy,
    expected_status=None,
):
    """Advance one explicitly selected order by one authorized stage.

    Existing services retain responsibility for durable locking,
    independent verification, fee limits, immutable publication
    bindings and irreversible submission-attempt protection.

    Payment collection and fulfillment remain independent:
    disabling new checkout need not strand already-paid orders.
    """

    enabled()

    require(
        not transaction.get_connection().in_atomic_block,
        "Commercial runtime requires an outermost invocation",
    )

    require(
        isinstance(runtime, ReadOnlyRuntime),
        "Trusted read-only runtime required",
    )

    require(
        callable(publisher_rpc),
        "Explicit trusted publisher RPC required",
    )

    require(
        isinstance(policy, CommercialFundingPolicy),
        "Explicit funding policy required",
    )

    policy.validate()

    try:
        order_id = UUID(str(order_id))
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid commercial order identity") from None

    order = BTCForeverOrder.objects.get(pk=order_id)

    if expected_status is not None:
        require(
            expected_status in {
                "payment_review",
                "paid",
                "prepared",
                "submitted",
            },
            "Invalid worker selection state",
        )

        if order.status != expected_status:
            return {"action": "state_changed"}

    if order.status in {
        "review",
        "rejected",
        "approved",
        "awaiting_payment",
    }:
        return {"action": "waiting"}

    require(
        order.status in {
            "payment_review",
            "paid",
            "prepared",
            "submitted",
            "confirmed",
            "reorg",
        },
        "Unsupported commercial order state",
    )

    require(
        order.payment_method in PAYMENT_RAILS,
        "Unsupported commercial payment rail",
    )

    assert_approved(order)

    if order.status == "payment_review":
        if order.payment_method == "sui":
            # Never manufacture wallet proof or initiate a transfer.
            # Existing customer SUI verification owns this transition.
            return {"action": "awaiting_sui_verification"}

        runtime.authorize_reported_btcpay(
            order_id=order.pk,
        )

        return {"action": "payment_authorization_checked"}

    # Use the same wallet identity already bound to the trusted
    # read-only runtime. No separately supplied destination.
    expected_wallet = runtime._expected_wallet

    if order.status == "paid":
        fund_and_prepare_mainnet_publication(
            order_id=order.pk,
            rpc=publisher_rpc,
            reverify_payment=runtime.reverify_payment,
            expected_wallet=expected_wallet,
            fee_sats=policy.fee_sats,
            max_fee_sats=policy.max_fee_sats,
            max_fee_rate_sat_vb=policy.max_fee_rate_sat_vb,
            min_input_confirmations=policy.min_input_confirmations,
            min_change_sats=policy.min_change_sats,
        )

        return {"action": "publication_prepared"}

    if order.status == "prepared":
        # The established submission service owns its durable claim.
        # An existing or interrupted attempt cannot authorize a resend.
        submit_mainnet_publication(
            order_id=order.pk,
            rpc=publisher_rpc,
            reverify_payment=runtime.reverify_payment,
            expected_wallet=expected_wallet,
            max_fee_sats=policy.max_fee_sats,
            max_fee_rate_sat_vb=policy.max_fee_rate_sat_vb,
            min_input_confirmations=policy.min_input_confirmations,
        )

        return {"action": "submission_checked"}

    # Initial release, explicit reconfirmation or receipt inspection
    # only. The existing release service decides visibility using
    # fresh independent payment and Bitcoin confirmation proofs.
    receipt_policy = public_receipt_policy()

    require(
        receipt_policy is not None,
        "Invalid commercial receipt policy",
    )

    released = refresh_mainnet_public_release(
        order_id=order.pk,
        rpc=runtime.publisher_rpc,
        reverify_payment=runtime.reverify_payment,
        expected_wallet=expected_wallet,
        min_confirmations=receipt_policy[0],
    )

    return {
        "action": "receipt_checked",
        "public": released is True,
    }
