"""Internal mainnet preparation journal.

Requires independently authorized payment and validated
signed transaction bytes from trusted server-side code.

No input selection, signing, broadcasting, network client,
public route or autonomous worker.
"""

from django.conf import settings
from django.db import connection, transaction

from .btc_forever_contract import message_digest

from .btc_forever_publication_prepare import require

from .btc_forever_publication_journal import (
    lock_order,
    check_payment,
)

from .btc_forever_mainnet_publisher import (
    _enabled as validation_enabled,
    validate_mainnet_prepared_transaction,
)

from .models import (
    BTCForeverPublication,
    BTCForeverPublicationInput,
)


def _enabled():
    require(
        getattr(
            settings,
            "BTC_FOREVER_MAINNET_JOURNAL_ENABLED",
            False,
        ) is True,
        "Mainnet preparation journal disabled",
    )

    validation_enabled()


def _lock_mainnet_publisher():
    """Serialize publisher funding and journal preparation."""
    require(
        connection.vendor == "postgresql"
        and connection.in_atomic_block,
        "PostgreSQL publisher transaction required",
    )

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s)",
            [0x46414E5A425443],
        )


@transaction.atomic(durable=True)
def prepare_mainnet_publication(
    *,
    order_id,
    rpc,
    reverify_payment,
    signed_hex,
    expected_wallet,
    max_fee_sats,
    max_fee_rate_sat_vb,
    min_input_confirmations,
):
    """Atomically prepare one immutable publication.

    This function never creates signed bytes or submits
    transactions. Existing journals must be reconciled
    separately once they leave the prepared state.
    """
    _enabled()
    _lock_mainnet_publisher()

    order, intent = lock_order(order_id)

    check_payment(order, intent, reverify_payment)

    return _prepare_locked_mainnet_publication(
        order=order,
        rpc=rpc,
        signed_hex=signed_hex,
        expected_wallet=expected_wallet,
        max_fee_sats=max_fee_sats,
        max_fee_rate_sat_vb=max_fee_rate_sat_vb,
        min_input_confirmations=min_input_confirmations,
    )


def _prepare_locked_mainnet_publication(
    *,
    order,
    rpc,
    signed_hex,
    expected_wallet,
    max_fee_sats,
    max_fee_rate_sat_vb,
    min_input_confirmations,
):
    require(
        connection.in_atomic_block,
        "Locked publisher transaction required",
    )
    _enabled()

    existing = (
        BTCForeverPublication.objects.select_for_update()
        .filter(order=order)
        .first()
    )

    if existing is not None:
        require(
            existing.network == "main"
            and existing.binding_sha256
                == order.binding_sha256
            and existing.message_sha256
                == message_digest(order.message)
            and existing.status == "prepared"
            and order.status == "prepared"
            and existing.visible is False,
            "Existing mainnet journal binding mismatch",
        )

        require(
            existing.signed_hex == signed_hex,
            "Replacement publication rejected",
        )

    else:
        require(
            order.status == "paid",
            "Authorized paid order required",
        )

    proof = validate_mainnet_prepared_transaction(
        rpc,
        signed_hex=signed_hex,
        message=order.message,
        expected_wallet=expected_wallet,
        max_fee_sats=max_fee_sats,
        max_fee_rate_sat_vb=max_fee_rate_sat_vb,
        min_input_confirmations=min_input_confirmations,
    )

    require(
        proof["network"] == "main"
        and proof["signed_hex"] == signed_hex
        and proof["message_sha256"]
            == message_digest(order.message),
        "Mainnet preparation proof mismatch",
    )

    expected_inputs = sorted(
        (
            "main",
            item["txid"],
            item["vout"],
        )
        for item in proof["inputs"]
    )

    require(
        bool(expected_inputs)
        and len(expected_inputs) == len(set(expected_inputs)),
        "Invalid mainnet input reservation set",
    )

    if existing is not None:
        require(
            existing.txid == proof["txid"]
            and existing.op_return_vout
                == proof["op_return_vout"]
            and existing.fee_sats == proof["fee_sats"],
            "Existing mainnet transaction proof mismatch",
        )

        actual = list(
            existing.inputs.order_by(
                "previous_txid", "previous_vout"
            ).values_list(
                "network",
                "previous_txid",
                "previous_vout",
            )
        )

        require(
            actual == expected_inputs,
            "Mainnet input reservation mismatch",
        )

        return existing.pk

    row = BTCForeverPublication.objects.create(
        order=order,
        network="main",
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
            network=network,
            previous_txid=txid,
            previous_vout=vout,
        )
        for network, txid, vout in expected_inputs
    ])

    order.status = "prepared"

    order.save(update_fields=[
        "status", "updated_at",
    ])

    return row.pk
