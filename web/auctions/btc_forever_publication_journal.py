"""Regtest-only durable publication journal.

Internal service, not a public endpoint or autonomous worker.
Payment verification callback must be trusted server-side code.
No production payment verifier is wired to this module.
"""

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import (
    BTCForeverOrder,
    BTCForeverPublication,
    BTCForeverPublicationInput,
    PaymentIntent,
)

from .btc_forever_authorization import (
    assert_authorized,
    claim_keys,
)

from .btc_forever_contract import message_digest

from .btc_forever_publication_prepare import (
    require,
    validate_prepared_transaction,
)

from .btc_forever_publication_transport import (
    check_network,
    observe_signed,
    submit_signed,
)


def enabled():
    require(
        getattr(settings, "BTC_FOREVER_ENABLED", False)
        and getattr(
            settings,
            "BTC_FOREVER_PUBLICATION_ENABLED",
            False,
        )
        and getattr(
            settings,
            "BTC_FOREVER_REGTEST_PUBLICATION_ENABLED",
            False,
        ),
        "Regtest publication disabled",
    )


def lock_order(order_id):
    intent_id = (
        BTCForeverOrder.objects
        .values_list("payment_intent_id", flat=True)
        .get(pk=order_id)
    )

    require(intent_id is not None, "Payment intent required")

    intent = (
        PaymentIntent.objects.select_for_update()
        .get(pk=intent_id)
    )

    order = (
        BTCForeverOrder.objects.select_for_update()
        .get(pk=order_id)
    )

    require(
        order.payment_intent_id == intent.pk,
        "Payment intent changed",
    )

    assert_authorized(order)

    return order, intent


def check_payment(order, intent, reverify_payment):
    require(
        callable(reverify_payment),
        "Independent payment reverification required",
    )

    proof = reverify_payment(order)

    expected = list(
        order.payment_claims.order_by(
            "rail", "external_id"
        ).values_list("rail", "external_id")
    )

    require(
        claim_keys(order, intent, proof) == expected,
        "Current payment proof mismatch",
    )


def check_journal(order, row):
    require(
        row.network == "regtest"
        and row.binding_sha256 == order.binding_sha256
        and row.message_sha256 == message_digest(order.message)
        and row.status == order.status
        and row.visible is False,
        "Publication journal binding mismatch",
    )


def check_reserved_inputs(rpc, row):
    check_network(rpc)

    decoded = rpc("decoderawtransaction", row.signed_hex)

    require(
        decoded["txid"] == row.txid,
        "Reserved transaction identity mismatch",
    )

    keys = sorted(
        (item["txid"], item["vout"])
        for item in decoded["vin"]
    )

    actual = list(
        row.inputs.order_by(
            "previous_txid", "previous_vout"
        ).values_list(
            "previous_txid", "previous_vout"
        )
    )

    require(
        bool(keys)
        and len(keys) == len(set(keys))
        and keys == actual
        and not row.inputs.exclude(
            network=row.network
        ).exists(),
        "Publication input reservation mismatch",
    )


@transaction.atomic(durable=True)
def prepare_publication(
    *,
    order_id,
    rpc,
    reverify_payment,
    signed_hex,
    max_fee_sats,
):
    enabled()

    order, intent = lock_order(order_id)

    check_payment(order, intent, reverify_payment)

    existing = (
        BTCForeverPublication.objects.select_for_update()
        .filter(order=order)
        .first()
    )

    if existing is not None:
        check_journal(order, existing)

        require(
            existing.signed_hex == signed_hex,
            "Replacement publication rejected",
        )

        check_reserved_inputs(rpc, existing)

        return existing.pk

    require(order.status == "paid", "Paid order required")

    proof = validate_prepared_transaction(
        rpc,
        signed_hex=signed_hex,
        message=order.message,
        max_fee_sats=max_fee_sats,
    )

    row = BTCForeverPublication.objects.create(
        order=order,
        network="regtest",
        binding_sha256=order.binding_sha256,
        message_sha256=proof["message_sha256"],
        txid=proof["txid"],
        signed_hex=proof["signed_hex"],
        status="prepared",
        op_return_vout=proof["op_return_vout"],
        fee_sats=proof["fee_sats"],
        visible=False,
    )

    BTCForeverPublicationInput.objects.bulk_create([
        BTCForeverPublicationInput(
            publication=row,
            network=row.network,
            previous_txid=item["txid"],
            previous_vout=item["vout"],
        )
        for item in proof["inputs"]
    ])

    order.status = "prepared"
    order.save(update_fields=["status", "updated_at"])

    return row.pk


def apply_observation(order, row, observed):
    status = observed["status"]

    require(
        status in {
            "unknown", "submitted", "confirmed", "conflicted"
        },
        "Unknown publication observation",
    )

    if status == "confirmed":
        receipt = observed["receipt"]

        require(
            receipt["txid"] == row.txid
            and receipt["network"] == "regtest"
            and receipt["op_return_vout"] == row.op_return_vout,
            "Receipt binding mismatch",
        )

        row.status = "confirmed"
        row.block_height = receipt["block_height"]
        row.block_hash = receipt["block_hash"]
        row.block_transaction_count = (
            receipt["block_transaction_count"]
        )
        row.block_tx_index = receipt["block_tx_index"]
        row.confirmations = receipt["confirmations"]
        row.verified_at = timezone.now()

    else:
        if (
            row.status in {"confirmed", "reorg"}
            or status == "conflicted"
        ):
            row.status = "reorg"

        elif status == "submitted":
            row.status = "submitted"

        row.block_height = None
        row.block_hash = ""
        row.block_transaction_count = None
        row.block_tx_index = None
        row.confirmations = 0
        row.verified_at = None

    row.visible = False

    row.save(update_fields=[
        "status",
        "block_height",
        "block_hash",
        "block_transaction_count",
        "block_tx_index",
        "confirmations",
        "verified_at",
        "visible",
        "updated_at",
    ])

    order.status = row.status
    order.save(update_fields=["status", "updated_at"])

    return row.status


@transaction.atomic(durable=True)
def process_publication(
    *,
    order_id,
    rpc,
    reverify_payment,
    max_fee_sats,
    submit=False,
):
    enabled()

    order, intent = lock_order(order_id)

    row = (
        BTCForeverPublication.objects.select_for_update()
        .get(order=order)
    )

    check_journal(order, row)

    arguments = {
        "txid": row.txid,
        "signed_hex": row.signed_hex,
        "message": order.message,
    }

    if submit:
        check_payment(order, intent, reverify_payment)
        check_reserved_inputs(rpc, row)

        observed = submit_signed(
            rpc,
            **arguments,
            max_fee_sats=max_fee_sats,
        )

    else:
        check_reserved_inputs(rpc, row)
        observed = observe_signed(rpc, **arguments)

    return apply_observation(order, row, observed)
