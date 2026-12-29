"""Explicit private service for public receipt release and refresh.

No Bitcoin network client, signing, funding, submission,
public endpoint, provider integration or autonomous worker.
"""

from django.conf import settings
from django.db import transaction

from .btc_forever_authorization import assert_authorized

from .btc_forever_mainnet_observation import (
    _enabled as observation_enabled,
    _ObservationRPC,
    _check_journal,
    _check_signed_transaction,
    _observe,
    _apply_observation,
)

from .btc_forever_mainnet_publisher import _snapshot

from .btc_forever_publication_journal import check_payment

from .btc_forever_publication_prepare import require

from .btc_forever_wall import (
    public_receipt_policy,
    wall_enabled,
)

from .models import (
    BTCForeverOrder,
    BTCForeverPublication,
    PaymentIntent,
)


def _enabled():
    require(
        getattr(
            settings,
            "BTC_FOREVER_MAINNET_PUBLIC_RELEASE_ENABLED",
            False,
        ) is True,
        "Mainnet public release disabled",
    )

    observation_enabled()

    require(
        wall_enabled(),
        "Public wall disabled",
    )


def _automatic_refresh_enabled():
    require(
        getattr(
            settings,
            "BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED",
            False,
        ) is True,
        "Automatic receipt refresh disabled",
    )


def refresh_mainnet_public_release(
    *,
    order_id,
    rpc,
    reverify_payment,
    expected_wallet,
    min_confirmations,
    _automatic_target=None,
):
    """Refresh visibility only after fresh payment and chain proofs.

    Uses an outer transaction for visibility revocation and a
    nested savepoint for verification. A verification exception
    rolls back the verification changes, but commits the hiding
    of the existing mainnet receipt before propagating the error.

    Call explicitly for initial release and subsequent refresh.
    No automatic scheduling is provided by this service.

    An internal automatic target binds an already-visible receipt
    to its selected publication ID and exact receipt version.
    Private or concurrently changed receipts cannot be reactivated
    by a stale automatic refresh request.
    """

    _enabled()

    if _automatic_target is not None:
        _automatic_refresh_enabled()

    policy = public_receipt_policy()

    require(
        policy is not None,
        "Invalid public receipt policy",
    )

    require(
        type(min_confirmations) is int
        and min_confirmations >= policy[0],
        "Insufficient release confirmation policy",
    )

    require(
        isinstance(expected_wallet, str)
        and bool(expected_wallet)
        and expected_wallet == expected_wallet.strip(),
        "Invalid expected publisher wallet",
    )

    require(
        callable(rpc)
        and callable(reverify_payment),
        "Trusted independent verification required",
    )

    failure = None
    released = False

    with transaction.atomic(durable=True):
        _enabled()

        # Preserve the established lock order:
        # payment intent, order, publication, reservations.
        intent_id = (
            BTCForeverOrder.objects
            .values_list("payment_intent_id", flat=True)
            .get(pk=order_id)
        )

        intent = None

        if intent_id is not None:
            intent = (
                PaymentIntent.objects.select_for_update()
                .filter(pk=intent_id)
                .first()
            )

        order = (
            BTCForeverOrder.objects.select_for_update()
            .get(pk=order_id)
        )

        row = (
            BTCForeverPublication.objects.select_for_update()
            .filter(order=order)
            .first()
        )

        require(
            row is not None and row.network == "main",
            "Existing mainnet publication required",
        )

        if _automatic_target is not None:
            _automatic_refresh_enabled()

            if (
                not row.visible
                or row.status != "confirmed"
                or order.status != "confirmed"
                or (
                    row.pk,
                    row.verified_at,
                    row.updated_at,
                ) != _automatic_target
            ):
                return None

        # Revoke visibility before entering the verification
        # savepoint. Preserve all historical receipt fields.
        if row.visible:
            row.visible = False

            row.save(update_fields=[
                "visible",
                "updated_at",
            ])

        try:
            with transaction.atomic():
                require(
                    intent is not None
                    and order.payment_intent_id == intent.pk,
                    "Publication payment intent changed",
                )

                assert_authorized(order)

                _check_journal(order, row)

                check_payment(
                    order,
                    intent,
                    reverify_payment,
                )

                readonly = _ObservationRPC(rpc)

                tip = _snapshot(
                    readonly,
                    expected_wallet,
                )

                _check_signed_transaction(
                    readonly, order, row
                )

                observed = _observe(
                    readonly, order, row
                )

                if (
                    row.status == "confirmed"
                    and observed["status"] != "confirmed"
                ):
                    require(
                        readonly(
                            "getblockhash",
                            row.block_height,
                        ) != row.block_hash,
                        "Stored confirmation remains on active chain",
                    )

                require(
                    _snapshot(
                        readonly,
                        expected_wallet,
                    ) == tip,
                    "Bitcoin chain changed during release verification",
                )

                status = _apply_observation(
                    order,
                    row,
                    observed,
                )

                if (
                    status == "confirmed"
                    and row.confirmations >= min_confirmations
                ):
                    # Final payment check takes place after
                    # independent confirmation verification.
                    check_payment(
                        order,
                        intent,
                        reverify_payment,
                    )

                    require(
                        _snapshot(
                            readonly,
                            expected_wallet,
                        ) == tip,
                        "Bitcoin chain changed before public release",
                    )

                    require(
                        row.block_height is not None
                        and row.block_height >= 1
                        and row.block_transaction_count > 0
                        and 0 <= row.block_tx_index
                            < row.block_transaction_count,
                        "Invalid public receipt coordinates",
                    )

                    row.visible = True

                    row.save(update_fields=[
                        "visible",
                        "updated_at",
                    ])

                    released = True

        except Exception as exc:
            # Nested changes are rolled back. The outer
            # visibility revocation remains eligible to commit.
            failure = exc
            released = False

    if failure is not None:
        raise failure

    return released
