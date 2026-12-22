"""One-time signup rewards shared by FANZ registration paths."""

from django.contrib.auth import get_user_model
from django.db import transaction

from .models import BidWallet, WalletTransaction


SIGNUP_BONUS = 50
REFERRAL_BONUS = 50


@transaction.atomic
def grant_signup_wallet_rewards(
    *,
    user,
    code_factory,
    signup_reference,
    referral_reference,
    referral_code=None,
):
    # Serialize provisioning of this account without obstructing
    # foreign-key references to other users.
    user = get_user_model().objects.select_for_update(
        no_key=True,
    ).get(pk=user.pk)

    snapshot, _ = BidWallet.objects.get_or_create(
        user=user,
    )

    referrer_id = snapshot.referred_by_id
    referrer_wallet_id = None

    # Never add historical referrals or rewards after signup
    # compensation has already been delivered.
    if (
        not snapshot.signup_bonus_given
        and not snapshot.referral_bonus_given
    ):
        if referrer_id is None and referral_code:
            referrer_id = BidWallet.objects.filter(
                referral_code=referral_code,
            ).exclude(
                user_id=user.pk,
            ).values_list("user_id", flat=True).first()

        if referrer_id and referrer_id != user.pk:
            referrer_wallet, _ = BidWallet.objects.get_or_create(
                user_id=referrer_id,
            )
            referrer_wallet_id = referrer_wallet.pk

    wallet_ids = {snapshot.pk}

    if referrer_wallet_id:
        wallet_ids.add(referrer_wallet_id)

    # Consistent wallet lock ordering for concurrent referrals.
    wallets = {
        wallet.pk: wallet
        for wallet in BidWallet.objects.select_for_update().filter(
            pk__in=wallet_ids,
        ).order_by("pk")
    }

    wallet = wallets[snapshot.pk]

    if wallet.referred_by_id != snapshot.referred_by_id:
        raise RuntimeError("Signup referral identity changed.")

    fields = []

    if not wallet.pay_code:
        wallet.pay_code = code_factory()
        fields.append("pay_code")

    if not wallet.referral_code:
        wallet.referral_code = code_factory()
        fields.append("referral_code")

    if wallet.signup_bonus_given:
        if fields:
            wallet.save(update_fields=fields)
        return wallet, False

    wallet.credits += SIGNUP_BONUS
    wallet.signup_bonus_given = True

    fields.extend([
        "credits",
        "signup_bonus_given",
    ])

    WalletTransaction.objects.create(
        sender=None,
        receiver=wallet,
        amount=SIGNUP_BONUS,
        transaction_type="bonus",
        reference=signup_reference,
    )

    if referrer_wallet_id and not wallet.referral_bonus_given:
        referrer = wallets[referrer_wallet_id]

        if wallet.referred_by_id is None:
            wallet.referred_by_id = referrer.user_id
            fields.append("referred_by")

        referrer.credits += REFERRAL_BONUS
        referrer.save(update_fields=["credits"])

        WalletTransaction.objects.create(
            sender=None,
            receiver=referrer,
            amount=REFERRAL_BONUS,
            transaction_type="commission",
            reference=referral_reference,
        )

        wallet.referral_bonus_given = True
        fields.append("referral_bonus_given")

    wallet.save(update_fields=fields)

    return wallet, True
