"""Durable payment authorization for BTC Forever.

No transaction signing, broadcasting or publication execution.
"""

import hashlib
import json
import re

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .btc_forever_contract import PAYMENT_RAILS
from .btc_forever_services import (
    BTCForeverError,
    assert_payment_intent,
)
from .btc_forever_chain_verification import (
    outpoint,
    verify_btcpay_chain_report,
)
from .btc_forever_sui_verification import verify_sui_order
from .btcpay import get_invoice, get_invoice_payment_methods
from .models import (
    BTCForeverOrder,
    BTCForeverPaymentClaim,
    PaymentIntent,
)
from .sui_payment_services import _lock_unique_sui_digest


KEY = "btc_forever_payment_authorization_v1"

AUTHORIZED_STATES = {
    "paid", "prepared", "submitted", "confirmed", "reorg",
}


def require(condition, message):
    if not condition:
        raise BTCForeverError(message)


def enabled():
    require(
        getattr(settings, "BTC_FOREVER_ENABLED", False)
        and getattr(
            settings,
            "BTC_FOREVER_PAYMENT_AUTHORIZATION_ENABLED",
            False,
        ),
        "Payment authorization disabled",
    )


def fingerprint(proof):
    return hashlib.sha256(
        json.dumps(
            proof,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def claim_keys(order, intent, proof):
    assert_payment_intent(order, intent)

    require(
        isinstance(proof, dict)
        and proof.get("order_id") == str(order.pk)
        and str(proof.get("intent_id")) == str(intent.pk)
        and proof.get("binding_sha256")
            == order.binding_sha256
        and proof.get("payment_binding_sha256")
            == order.payment_binding_sha256
        and proof.get("publication_authorized") is False,
        "Payment proof binding mismatch",
    )

    rail = PAYMENT_RAILS[order.payment_method][1]

    if order.payment_method in {"btc", "doge"}:
        require(
            proof.get("rail") == rail
            and proof.get("provider_verified") is True
            and proof.get("chain_verified") is True
            and proof.get("invoice_id")
                == intent.btcpay_invoice_id
            and bool(intent.btcpay_invoice_id),
            "Independent on-chain payment proof required",
        )

        identities = proof.get("payment_ids")
        outputs = proof.get("payment_outputs")

        require(
            isinstance(identities, list)
            and bool(identities)
            and isinstance(outputs, list)
            and all(
                isinstance(p, dict)
                for p in outputs
            ),
            "Payment outputs required",
        )

        require(
            all(isinstance(i, str) for i in identities)
            and len(identities) == len(set(identities))
            and sorted(identities) == sorted(
                p.get("payment_id", "")
                for p in outputs
            ),
            "Payment output identity mismatch",
        )

        for identity in identities:
            outpoint(identity)

    else:
        digest = proof.get("tx_digest")

        require(
            proof.get("wallet_verified") is True
            and proof.get("checkpoint_verified") is True
            and proof.get("network") == "mainnet"
            and isinstance(digest, str)
            and bool(re.fullmatch(
                r"[1-9A-HJ-NP-Za-km-z]{32,44}",
                digest,
            )),
            "Dedicated SUI payment proof required",
        )

        identities = [digest]

    return sorted(
        (rail, identity)
        for identity in identities
    )


def assert_authorized(order):
    intent = order.payment_intent

    require(
        intent is not None
        and order.status in AUTHORIZED_STATES
        and order.paid_at is not None
        and intent.paid_at is not None
        and intent.status in {"settled", "fulfilled"},
        "Payment authorization required",
    )

    record = (intent.metadata or {}).get(KEY)

    require(
        isinstance(record, dict)
        and record.get("version") == 1,
        "Authorization record missing",
    )

    proof = record.get("proof")

    require(
        isinstance(proof, dict)
        and fingerprint(proof)
            == record.get("proof_sha256"),
        "Authorization fingerprint mismatch",
    )

    expected = claim_keys(order, intent, proof)

    actual = list(
        order.payment_claims.order_by(
            "rail", "external_id"
        ).values_list("rail", "external_id")
    )

    require(
        expected == actual,
        "Durable payment claim mismatch",
    )

    if order.payment_method == "sui":
        require(
            intent.settlement_reference
                == proof.get("tx_digest"),
            "SUI settlement reference mismatch",
        )

    return record


def locked_order(order_id, buyer_id=None):
    query = BTCForeverOrder.objects.filter(pk=order_id)

    if buyer_id is not None:
        query = query.filter(buyer_id=buyer_id)

    intent_id = query.values_list(
        "payment_intent_id", flat=True
    ).first()

    require(intent_id is not None, "Payment order not found")

    intent = PaymentIntent.objects.select_for_update().get(
        pk=intent_id
    )

    order = query.select_for_update().get(
        payment_intent_id=intent.pk
    )

    assert_payment_intent(order, intent)

    return order, intent


def record_authorization(order, intent, proof):
    """Internal only; proof must come from the server verifier."""

    require(
        transaction.get_connection().in_atomic_block,
        "Atomic authorization required",
    )

    require(
        order.paid_at is None
        and KEY not in (intent.metadata or {}),
        "Order already authorized",
    )

    keys = claim_keys(order, intent, proof)

    # Sorted claims avoid inconsistent lock ordering.
    for rail, identity in keys:
        claim, _ = (
            BTCForeverPaymentClaim.objects.get_or_create(
                rail=rail,
                external_id=identity,
                defaults={"order": order},
            )
        )

        require(
            claim.order_id == order.pk,
            "Blockchain payment already claimed",
        )

    now = timezone.now()

    if order.payment_method == "sui":
        digest = proof["tx_digest"]

        _lock_unique_sui_digest(intent, digest)

        intent.settlement_reference = digest
        intent.status = "settled"
        intent.paid_at = now

    metadata = dict(intent.metadata or {})

    metadata[KEY] = {
        "version": 1,
        "authorized_at": now.isoformat(),
        "proof": proof,
        "proof_sha256": fingerprint(proof),
    }

    intent.metadata = metadata

    intent.save(update_fields=[
        "metadata",
        "status",
        "settlement_reference",
        "paid_at",
        "updated_at",
    ])

    order.status = "paid"
    order.paid_at = now

    order.save(update_fields=[
        "status", "paid_at", "updated_at"
    ])

    order.refresh_from_db()
    return assert_authorized(order)


@transaction.atomic
def authorize_btcpay(*, order_id, rpc, _runtime=None):
    enabled()

    require(
        getattr(
            settings,
            "BTC_FOREVER_PAYMENT_VERIFICATION_ENABLED",
            False,
        ),
        "BTCPay verification disabled",
    )

    if _runtime is not None:
        from .btc_forever_readonly_runtime import (
            ReadOnlyRuntime,
        )

        require(
            isinstance(_runtime, ReadOnlyRuntime)
            and rpc is None
            and getattr(
                settings,
                "BTC_FOREVER_READONLY_RUNTIME_ENABLED",
                False,
            ) is True,
            "Explicit trusted settlement runtime required",
        )

    order, intent = locked_order(order_id)

    require(
        order.payment_method in {"btc", "doge"},
        "BTC/DOGE order required",
    )

    if order.status in AUTHORIZED_STATES:
        return assert_authorized(order)

    require(
        order.status == "payment_review"
        and intent.status == "settled"
        and intent.paid_at is not None
        and bool(intent.btcpay_invoice_id),
        "Reported settlement required",
    )

    if _runtime is None:
        invoice = get_invoice(intent.btcpay_invoice_id)

        methods = get_invoice_payment_methods(
            intent.btcpay_invoice_id
        )
    else:
        rail = PAYMENT_RAILS[order.payment_method][1]

        invoice = _runtime.invoice(
            intent.btcpay_invoice_id
        )

        methods = _runtime.payment_methods(
            intent.btcpay_invoice_id
        )

        def rpc(method, *args):
            return _runtime.payment_rpc(
                rail, method, *args
            )

    from .payment_policy import (
        required_btcpay_confirmations,
    )

    proof = verify_btcpay_chain_report(
        order,
        invoice=invoice,
        payment_methods=methods,
        rpc=rpc,
        minimum_confirmations=max(
            1,
            required_btcpay_confirmations(intent),
        ),
    )

    return record_authorization(order, intent, proof)


@transaction.atomic
def authorize_sui(
    *,
    buyer,
    order_id,
    tx_digest,
    payer_address,
    signature,
):
    enabled()

    require(
        getattr(
            settings,
            "BTC_FOREVER_SUI_VERIFICATION_ENABLED",
            False,
        )
        and buyer.is_authenticated
        and buyer.is_active,
        "SUI authorization unavailable",
    )

    order, intent = locked_order(
        order_id,
        buyer_id=buyer.pk,
    )

    require(
        order.payment_method == "sui",
        "SUI order required",
    )

    if order.status in AUTHORIZED_STATES:
        record = assert_authorized(order)

        require(
            record["proof"]["tx_digest"] == tx_digest
            and record["proof"]["payer_address"]
                == payer_address,
            "Existing SUI authorization mismatch",
        )

        return record

    require(
        order.status == "awaiting_payment"
        and intent.status in {
            "created", "invoice_created", "processing",
        }
        and intent.paid_at is None
        and not intent.settlement_reference,
        "Invalid SUI authorization state",
    )

    proof = verify_sui_order(
        buyer=buyer,
        order_id=order.pk,
        tx_digest=tx_digest,
        payer_address=payer_address,
        signature=signature,
    )

    require(
        proof.get("tx_digest") == tx_digest
        and proof.get("payer_address") == payer_address,
        "SUI proof identity mismatch",
    )

    return record_authorization(order, intent, proof)
