"""Validate explicit commercial configuration without provider calls."""

from django.conf import settings

from .btc_forever_checkout_transport import destination
from .btc_forever_commercial_runtime import (
    CommercialFundingPolicy,
)
from .btc_forever_readonly_runtime import IDENTIFIER
from .btc_forever_services import BTCForeverError
from .btc_forever_wall import public_receipt_policy


def require(condition, message):
    if not condition:
        raise BTCForeverError(message)


def funding_policy():
    names = {
        "fee_sats": "BTC_FOREVER_FEE_SATS",
        "max_fee_sats": "BTC_FOREVER_MAX_FEE_SATS",
        "max_fee_rate_sat_vb":
            "BTC_FOREVER_MAX_FEE_RATE_SAT_VB",
        "min_input_confirmations":
            "BTC_FOREVER_MIN_INPUT_CONFIRMATIONS",
        "min_change_sats":
            "BTC_FOREVER_MIN_CHANGE_SATS",
    }

    values = {
        key: getattr(settings, name, None)
        for key, name in names.items()
    }

    require(
        all(
            type(value) is int and value > 0
            for value in values.values()
        ),
        "Explicit positive funding limits required",
    )

    require(
        values["fee_sats"] <= values["max_fee_sats"],
        "Configured fee exceeds funding fee cap",
    )

    policy = CommercialFundingPolicy(**values)
    policy.validate()

    return policy


def check_commercial_configuration():
    """Check configuration presence and binding syntax only.

    A successful result is not proof of endpoint reachability,
    wallet ownership, available funding or live financial readiness.
    """

    provider_settings = (
        "BTCPAY_URL",
        "BTCPAY_STORE_ID",
        "BTCPAY_API_KEY",
        "FANZ_SUI_URL",
        "FANZ_SUI_API_TOKEN",
    )

    require(
        all(
            isinstance(getattr(settings, name, None), str)
            and bool(getattr(settings, name).strip())
            for name in provider_settings
        ),
        "Required existing provider configuration missing",
    )

    store_id = settings.BTCPAY_STORE_ID

    require(
        IDENTIFIER.fullmatch(store_id) is not None,
        "Invalid configured BTCPay store identity",
    )

    require(
        destination("btc") == destination("doge"),
        "Inconsistent BTCPay checkout destinations",
    )

    destination("sui")

    wallet = getattr(
        settings,
        "BTC_FOREVER_PUBLISHER_WALLET",
        "",
    )

    require(
        isinstance(wallet, str)
        and IDENTIFIER.fullmatch(wallet) is not None,
        "Explicit publisher wallet identity required",
    )

    funding_policy()

    require(
        public_receipt_policy() is not None,
        "Invalid public receipt configuration",
    )

    return {
        "configuration_valid": True,
        "provider_requests": False,
        "production_transports_qualified": False,
    }
