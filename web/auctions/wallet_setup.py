import os
import qrcode
import secrets
import string
from django.conf import settings
from .qr_utils import make_branded_referral_qr
from .models import BidWallet, WalletTransaction
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.html import strip_tags
from django.utils.translation import gettext as _, override


SIGNUP_BONUS = 50
REFERRAL_BONUS = 50

def generate_referral_code(length=10):
    alphabet = string.ascii_uppercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))

def send_welcome_email(user, language="en"):
    if not user.email:
        return

    language = str(language).lower().split("-")[0]

    if language not in ("en", "es", "pt"):
        language = "en"

    from .email_preferences import essential_email_unsubscribe_url

    with override(language):
        unsubscribe_link = essential_email_unsubscribe_url(user)
        subject = _(
            "🎉 Welcome to FANZ — Your 50 FREE Credits Are Ready"
        )

        html_content = render_to_string(
            "auctions/welcome_email.html",
            {
                "user": user,
                "language": language,
                "unsubscribe_url": unsubscribe_link,
            },
        )

    text_content = strip_tags(html_content)
    if unsubscribe_link:
        text_content += "\n\n" + unsubscribe_link

    email = EmailMultiAlternatives(
        subject,
        text_content,
        to=[user.email],
    )

    email.attach_alternative(
        html_content,
        "text/html",
    )

    email.send(fail_silently=True)

def provision_user_wallet(
    user,
    referral_code=None,
    language="en",
):

    from .signup_rewards import grant_signup_wallet_rewards

    wallet, signup_awarded = grant_signup_wallet_rewards(
        user=user,
        referral_code=referral_code,
        code_factory=generate_referral_code,
        signup_reference="Signup bonus",
        referral_reference=f"Referral signup: {user.username}",
    )

    if signup_awarded:
        send_welcome_email(user, language=language)

    # ---------------------------------------------------
    # WALLET QR
    # ---------------------------------------------------
    qr_path = os.path.join(
        settings.MEDIA_ROOT,
        "qr_codes",
        f"{wallet.wallet_code}.png",
    )

    if not os.path.exists(qr_path):

        payment_url = (
            f"https://fanz.to/auctions/pay/"
            f"{wallet.pay_code}/"
        )

        img = qrcode.make(payment_url)

        os.makedirs(os.path.dirname(qr_path), exist_ok=True)

        img.save(qr_path)

    # ---------------------------------------------------
    # REFERRAL QR
    # ---------------------------------------------------
    ref_qr_path = os.path.join(
        settings.MEDIA_ROOT,
        "qr_codes",
        f"ref_{wallet.referral_code}.png",
    )

    if not os.path.exists(ref_qr_path):

        referral_url = (
            "https://fanz.to/auctions/signup/"
            f"?ref={wallet.referral_code}"
        )

        img = make_branded_referral_qr(referral_url)

        os.makedirs(os.path.dirname(ref_qr_path), exist_ok=True)

        img.save(ref_qr_path)

    return wallet



