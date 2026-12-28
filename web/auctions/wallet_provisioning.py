"""Provision wallet identities and QR files without awarding credits."""

import os
import re
import secrets
import tempfile
from pathlib import Path

import qrcode
from PIL import Image
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction

from .models import BidWallet
from .qr_utils import make_branded_referral_qr


def _assign_missing_code(wallet, field):
    if getattr(wallet, field):
        return

    for _ in range(20):
        code = secrets.token_hex(6)

        try:
            with transaction.atomic():
                setattr(wallet, field, code)
                wallet.save(update_fields=[field])
            return
        except IntegrityError:
            wallet.refresh_from_db(fields=[field])

            if getattr(wallet, field):
                return

    raise RuntimeError("Wallet identity provisioning failed.")


@transaction.atomic
def ensure_wallet_identity(user):
    user = get_user_model().objects.select_for_update(
        no_key=True
    ).get(pk=user.pk)

    if not user.is_active:
        raise ValueError("Account must be active.")

    wallet, _ = BidWallet.objects.get_or_create(user=user)

    wallet = BidWallet.objects.select_for_update().get(
        pk=wallet.pk
    )

    _assign_missing_code(wallet, "pay_code")
    _assign_missing_code(wallet, "referral_code")

    return wallet


def _valid_png(path):
    if path.is_symlink():
        raise ValueError("Invalid wallet QR destination.")

    try:
        with Image.open(path) as img:
            if img.format != "PNG":
                return False
            img.verify()
        return True
    except (OSError, ValueError):
        return False


def _ensure_png(path, factory):
    if _valid_png(path):
        return

    image = factory()
    path.parent.mkdir(parents=True, exist_ok=True)

    fd, temporary = tempfile.mkstemp(
        prefix=".wallet-qr-",
        suffix=".png",
        dir=path.parent,
    )

    os.close(fd)

    try:
        image.save(temporary, format="PNG")
        os.chmod(temporary, 0o644)

        if not _valid_png(path):
            os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def ensure_wallet_qrs(wallet):
    for code in (wallet.pay_code, wallet.referral_code):
        if not code or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,12}", code
        ):
            raise ValueError("Invalid wallet identity.")

    root = Path(settings.MEDIA_ROOT) / "qr_codes"

    _ensure_png(
        root / f"{wallet.wallet_code}.png",
        lambda: qrcode.make(
            "https://fanz.to/auctions/pay/"
            f"{wallet.pay_code}/"
        ),
    )

    _ensure_png(
        root / f"ref_{wallet.referral_code}.png",
        lambda: make_branded_referral_qr(
            "https://fanz.to/auctions/signup/"
            f"?ref={wallet.referral_code}"
        ),
    )


def provision_wallet(user):
    wallet = ensure_wallet_identity(user)
    ensure_wallet_qrs(wallet)
    return wallet
