"""Explicit environment configuration for BTC Forever commercial use.

No network access, provider construction, credentials discovery,
financial execution or implicit lab transport activation.
"""

COMMERCIAL_FLAGS = (
    "BTC_FOREVER_CUSTOMER_CHECKOUT_UI_ENABLED",
    "BTC_FOREVER_PROVIDER_CHECKOUT_ENABLED",
    "BTC_FOREVER_SUI_WALLET_ENABLED",
    "BTC_FOREVER_SUI_VERIFICATION_ENABLED",
    "BTC_FOREVER_PAYMENT_VERIFICATION_ENABLED",
    "BTC_FOREVER_PAYMENT_AUTHORIZATION_ENABLED",
    "BTC_FOREVER_PAYMENT_REVERIFICATION_ENABLED",
    "BTC_FOREVER_READONLY_RUNTIME_ENABLED",
    "BTC_FOREVER_COMMERCIAL_RUNTIME_ENABLED",
    "BTC_FOREVER_COMMERCIAL_WORKER_ENABLED",
    "BTC_FOREVER_MAINNET_PUBLISHER_VALIDATION_ENABLED",
    "BTC_FOREVER_MAINNET_FUNDING_ENABLED",
    "BTC_FOREVER_MAINNET_JOURNAL_ENABLED",
    "BTC_FOREVER_MAINNET_SUBMISSION_ENABLED",
    "BTC_FOREVER_MAINNET_OBSERVATION_ENABLED",
    "BTC_FOREVER_MAINNET_PUBLIC_RELEASE_ENABLED",
    "BTC_FOREVER_AUTOMATIC_RECEIPT_REFRESH_ENABLED",
    "BTC_FOREVER_OPERATOR_RECOVERY_ENABLED",
    "BTC_FOREVER_ENDPOINT_POLICY_ENABLED",
    "BTC_FOREVER_PRODUCTION_TRANSPORT_ENABLED",
    "BTC_FOREVER_WORKER_COMMAND_EXECUTION_ENABLED",
    "BTC_FOREVER_WORKER_SESSION_LOCK_ENABLED",
    "BTC_FOREVER_WORKER_SCHEDULE_ENABLED",
)

TEXT_SETTINGS = (
    "BTC_FOREVER_BTCPAY_CHECKOUT_ORIGIN",
    "BTC_FOREVER_SUI_RECIPIENT_ADDRESS",
    "BTC_FOREVER_PUBLISHER_WALLET",
    "BTC_FOREVER_PROVISIONING_TRUST_DIRECTORY",
    "BTC_FOREVER_PROVISIONING_BUNDLE_DIRECTORY",
)

FUNDING_SETTINGS = (
    "BTC_FOREVER_FEE_SATS",
    "BTC_FOREVER_MAX_FEE_SATS",
    "BTC_FOREVER_MAX_FEE_RATE_SAT_VB",
    "BTC_FOREVER_MIN_INPUT_CONFIRMATIONS",
    "BTC_FOREVER_MIN_CHANGE_SATS",
)

OPTIONAL_NUMERIC_SETTINGS = (
    "BTC_FOREVER_PUBLIC_MIN_CONFIRMATIONS",
    "BTC_FOREVER_PUBLIC_RECEIPT_MAX_AGE_SECONDS",
)


def positive_integer(value):
    if (
        type(value) is str
        and value.isascii()
        and value.isdecimal()
        and 1 <= len(value) <= 10
    ):
        parsed = int(value)

        if parsed > 0:
            return parsed

    return 0


PROVISIONING_ID_SETTINGS = (
    "BTC_FOREVER_PROVISIONING_TRUST_GID",
    "BTC_FOREVER_PROVISIONING_BUNDLE_UID",
    "BTC_FOREVER_PROVISIONING_BUNDLE_GID",
)


def provisioning_id(value):
    """Parse explicit Linux UID/GID; missing is not root."""
    if (
        type(value) is str
        and value.isascii()
        and value.isdecimal()
        and 1 <= len(value) <= 10
    ):
        parsed = int(value)

        if (
            str(parsed) == value
            and 0 <= parsed <= 4294967294
        ):
            return parsed

    return None


def commercial_environment(environ):
    result = {
        name: environ.get(name, "").lower() == "true"
        for name in COMMERCIAL_FLAGS
    }

    for name in TEXT_SETTINGS:
        result[name] = environ.get(name, "")

    for name in FUNDING_SETTINGS:
        result[name] = positive_integer(
            environ.get(name, "")
        )

    for name in OPTIONAL_NUMERIC_SETTINGS:
        if name in environ:
            result[name] = positive_integer(
                environ[name]
            )

    result["BTC_FOREVER_SCHEDULED_BATCH_LIMIT"] = (
        positive_integer(
            environ.get(
                "BTC_FOREVER_SCHEDULED_BATCH_LIMIT", ""
            )
        )
    )

    for name in PROVISIONING_ID_SETTINGS:
        result[name] = provisioning_id(
            environ.get(name, "")
        )

    return result
