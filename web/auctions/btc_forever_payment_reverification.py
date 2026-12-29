"""Read-only fresh evidence for an already authorized payment.

Dependencies are trusted injected provider and chain readers.
No provider configuration, settlement, signing, wallet mutation
or publication execution is performed here.
"""

from collections.abc import Mapping

from django.conf import settings
from django.db import transaction

from .btc_forever_authorization import (
    assert_authorized,
    claim_keys,
)

from .btc_forever_chain_verification import (
    outpoint,
    units,
    verify_chain_outputs,
)

from .btc_forever_payment_verification import (
    _verify_provider_report,
)

from .btc_forever_publication_journal import lock_order

from .btc_forever_services import BTCForeverError

from .btc_forever_sui_verification import (
    ATTEMPT,
    _checkpoint_proof,
    address,
    proof_message,
)

from .models import PaymentIntent

from .payment_policy import required_btcpay_confirmations


PAYMENT_RPC_METHODS = frozenset({
    "getblockchaininfo",
    "getblockhash",
    "getrawtransaction",
    "getblockheader",
    "getblock",
})


def require(condition, message):
    if not condition:
        raise BTCForeverError(message)


def _enabled():
    require(
        getattr(settings, "BTC_FOREVER_ENABLED", False) is True
        and getattr(
            settings,
            "BTC_FOREVER_PAYMENT_AUTHORIZATION_ENABLED",
            False,
        ) is True
        and getattr(
            settings,
            "BTC_FOREVER_PAYMENT_REVERIFICATION_ENABLED",
            False,
        ) is True,
        "Payment reverification disabled",
    )


class _PaymentReadOnlyRPC:

    def __init__(self, rpc):
        require(
            callable(rpc),
            "Trusted payment chain RPC required",
        )

        self._rpc = rpc

    def __call__(self, method, *args):
        require(
            method in PAYMENT_RPC_METHODS,
            "Payment RPC method prohibited",
        )

        return self._rpc(method, *args)


def _output_bindings(proof):
    outputs = proof.get("payment_outputs")

    require(
        isinstance(outputs, list) and bool(outputs),
        "Complete durable payment output evidence required",
    )

    result = []

    for output in outputs:
        require(
            isinstance(output, dict),
            "Malformed payment output proof",
        )

        identity = output.get("payment_id")
        txid, vout = outpoint(identity)

        destination = output.get("destination")
        atomic = output.get("atomic_units")

        require(
            output.get("txid") == txid
            and type(output.get("vout")) is int
            and output["vout"] == vout
            and isinstance(destination, str)
            and bool(destination)
            and isinstance(atomic, str)
            and atomic.isascii()
            and atomic.isdecimal()
            and int(atomic) > 0,
            "Incomplete durable payment output binding",
        )

        result.append((
            identity,
            txid,
            vout,
            destination,
            int(atomic),
        ))

    require(
        len(result) == len({item[0] for item in result}),
        "Duplicate durable payment output",
    )

    return sorted(result)


def _reverify_btcpay(
    order,
    intent,
    stored,
    *,
    invoice_reader,
    methods_reader,
    chain_rpcs,
    minimum_confirmations,
):
    require(
        getattr(
            settings,
            "BTC_FOREVER_PAYMENT_VERIFICATION_ENABLED",
            False,
        ) is True,
        "BTCPay verification disabled",
    )

    require(
        callable(invoice_reader)
        and callable(methods_reader)
        and isinstance(chain_rpcs, Mapping)
        and type(minimum_confirmations) is int
        and minimum_confirmations >= 1,
        "Trusted BTCPay reverification policy required",
    )

    rail = order.payment_method.upper() + "-CHAIN"

    readonly = _PaymentReadOnlyRPC(
        chain_rpcs.get(rail)
    )

    prior_outputs = _output_bindings(stored)

    required = max(
        1,
        minimum_confirmations,
        required_btcpay_confirmations(intent),
    )

    invoice = invoice_reader(
        intent.btcpay_invoice_id
    )

    methods = methods_reader(
        intent.btcpay_invoice_id
    )

    report = _verify_provider_report(
        order,
        invoice,
        methods,
        reverify=True,
    )

    fresh = verify_chain_outputs(
        readonly,
        provider_report=report,
        payment_methods=methods,
        minimum_confirmations=required,
    )

    require(
        fresh["invoice_id"] == stored.get("invoice_id")
        and fresh["rail"] == stored.get("rail")
        and fresh["amount_usd"] == stored.get("amount_usd")
        and units(fresh["received"]) == units(stored.get("received"))
        and fresh["confirmed_atomic_units"]
            == stored.get("confirmed_atomic_units")
        and _output_bindings(fresh) == prior_outputs,
        "Fresh payment output proof differs from durable authorization",
    )

    # Block hashes and confirmation counts may legitimately
    # change when an identical payment reconfirms.
    # The recipient, amount and outpoint may not change.
    return fresh


def _reverify_sui(
    order,
    intent,
    stored,
    *,
    sui_checkpoint_reader,
):
    require(
        getattr(
            settings,
            "BTC_FOREVER_SUI_VERIFICATION_ENABLED",
            False,
        ) is True,
        "SUI verification disabled",
    )

    require(
        callable(sui_checkpoint_reader),
        "Trusted SUI checkpoint reader required",
    )

    digest = stored.get("tx_digest")
    payer = address(stored.get("payer_address"))

    require(
        digest == intent.settlement_reference,
        "Existing SUI settlement digest mismatch",
    )

    message = proof_message(
        order,
        intent,
        digest,
        payer,
    )

    attempt = (intent.metadata or {}).get(ATTEMPT)

    require(
        isinstance(attempt, dict)
        and all(
            stored.get(key) == value
            for key, value in attempt.items()
        ),
        "Durable SUI attempt binding mismatch",
    )

    import hashlib

    require(
        hashlib.sha256(
            message.encode("utf-8")
        ).hexdigest() == stored.get("message_sha256"),
        "Durable SUI wallet-proof binding mismatch",
    )

    require(
        not PaymentIntent.objects.filter(
            settlement_source="sui",
            settlement_reference=digest,
        ).exclude(pk=intent.pk).exists(),
        "SUI digest claimed by another payment",
    )

    response = sui_checkpoint_reader(
        tx_digest=digest,
        recipient_address=attempt["recipient"],
        minimum_amount_mist=int(attempt["amount_mist"]),
        require_checkpoint=True,
    )

    # The original wallet signature was independently verified
    # during durable authorization. This rechecks its binding
    # and obtains fresh checkpoint evidence; it does not claim
    # to obtain or verify a new wallet signature.
    fresh = _checkpoint_proof(
        attempt=attempt,
        digest=digest,
        payer=payer,
        message=message,
        response=response,
    )

    require(
        fresh == stored,
        "Fresh SUI checkpoint differs from durable authorization",
    )

    return fresh


@transaction.atomic
def reverify_authorized_payment(
    order,
    *,
    invoice_reader=None,
    methods_reader=None,
    chain_rpcs=None,
    sui_checkpoint_reader=None,
    minimum_confirmations=1,
):
    """Return fresh evidence without modifying payment state."""

    _enabled()

    current, intent = lock_order(order.pk)

    require(
        current.pk == order.pk
        and current.binding_sha256 == order.binding_sha256
        and current.payment_binding_sha256
            == order.payment_binding_sha256
        and current.payment_intent_id == order.payment_intent_id,
        "Current payment binding mismatch",
    )

    record = assert_authorized(current)
    stored = record["proof"]

    if current.payment_method in {"btc", "doge"}:
        fresh = _reverify_btcpay(
            current,
            intent,
            stored,
            invoice_reader=invoice_reader,
            methods_reader=methods_reader,
            chain_rpcs=chain_rpcs,
            minimum_confirmations=minimum_confirmations,
        )

    elif current.payment_method == "sui":
        fresh = _reverify_sui(
            current,
            intent,
            stored,
            sui_checkpoint_reader=sui_checkpoint_reader,
        )

    else:
        raise BTCForeverError("Unsupported payment rail")

    require(
        claim_keys(current, intent, fresh)
            == claim_keys(current, intent, stored),
        "Fresh durable payment claim mismatch",
    )

    require(
        fresh.get("publication_authorized") is False,
        "Unexpected publication authorization",
    )

    return fresh
