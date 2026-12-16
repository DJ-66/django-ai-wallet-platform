EVENT_CREDIT_THRESHOLD = 100
PAYMENT_QR_CREDIT_THRESHOLD = 200


def can_create_events(user):
    if not user or not user.is_authenticated:
        return False

    wallet = getattr(user, "bidwallet", None)

    return bool(
        wallet
        and wallet.credits >= EVENT_CREDIT_THRESHOLD
    )


def meets_payment_qr_minimum(wallet):
    """Public display depends on the creator's balance, independent of SUI."""
    return wallet is not None and wallet.credits >= PAYMENT_QR_CREDIT_THRESHOLD
