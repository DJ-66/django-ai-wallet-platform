"""Presentation-only helpers for wallet activity."""

from django.utils.translation import gettext as _, pgettext


def transaction_label(tx):
    kind = tx.transaction_type
    reference = tx.reference or ""

    if kind == "bonus":
        if reference in ("Signup bonus", "Signup activation bonus"):
            return _("Signup Bonus")
        return _("Bonus")

    if kind == "commission":
        if reference.startswith(("Referral bonus for ", "Referral signup: ")):
            return _("Referral Commission")
        return _("Commission")

    if kind == "game":
        if reference.startswith("Bid on auction #"):
            return _("Auction Bid")
        return _("Game")

    if kind == "transfer":
        return _("Transfer")

    if kind == "tip":
        return pgettext("financial gratuity", "Tip")

    if kind in ("tip_fee", "unlock_fee"):
        return _("Platform Fee")

    if kind == "unlock":
        return _("Premium Unlock")

    if kind == "purchase":
        return _("Purchase")

    if kind == "credit_purchase":
        return _("Credit Purchase")

    if kind == "ai_message":
        return _("AI Chat")

    if kind == "autopost_subscription":
        return _("AutoPoster Subscription")

    if kind == "autopost_publication":
        return _("AutoPoster Publication")

    return _("Wallet Transaction")


def prepare_wallet_activity(tx, wallet):
    """Annotate a transaction for display without saving anything."""

    incoming = tx.receiver_id == wallet.pk
    outgoing = tx.sender_id == wallet.pk

    tx.display_label = transaction_label(tx)
    tx.display_direction = _("Activity")
    tx.display_direction_class = ""
    tx.display_amount_class = ""
    tx.display_sign = ""
    tx.display_counterparty = None

    if incoming and outgoing:
        if (
            tx.transaction_type == "commission"
            and (tx.reference or "").startswith("Commission:")
        ):
            tx.display_direction = _("Received")
            tx.display_direction_class = "received"
            tx.display_amount_class = "positive"
            tx.display_sign = "+"

    elif incoming:
        tx.display_direction = _("Received")
        tx.display_direction_class = "received"
        tx.display_amount_class = "positive"
        tx.display_sign = "+"

        if tx.sender_id:
            tx.display_counterparty = _("From %(username)s") % {
                "username": tx.sender.user.username,
            }

    elif outgoing:
        if tx.transaction_type in (
            "purchase",
            "game",
            "ai_message",
            "unlock",
            "tip_fee",
            "unlock_fee",
            "autopost_subscription",
            "autopost_publication",
        ):
            tx.display_direction = _("Spent")
        else:
            tx.display_direction = _("Sent")

        tx.display_direction_class = "sent"
        tx.display_amount_class = "negative"
        tx.display_sign = "-"

        if tx.receiver_id:
            tx.display_counterparty = _("To %(username)s") % {
                "username": tx.receiver.user.username,
            }

    return tx
