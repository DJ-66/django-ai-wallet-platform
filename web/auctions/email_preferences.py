"""Optional FANZ email notification preferences."""

from django.core import signing
from django.urls import reverse
from .models import UserProfile

SALT = "fanz.optional-email.unsubscribe.v1"


def optional_email_enabled(user):
    return UserProfile.objects.filter(
        user=user,
        email_notifications_enabled=True,
    ).exists()


def unsubscribe_url(user):
    token = signing.dumps(
        {"uid": user.pk, "email": user.email},
        salt=SALT,
    )

    return "https://fanz.to" + reverse(
        "email_unsubscribe",
        kwargs={"token": token},
    )


def essential_email_unsubscribe_url(user):
    """Optional footer must not prevent essential email delivery."""
    import logging

    try:
        return unsubscribe_url(user)
    except Exception:
        logging.getLogger(__name__).warning(
            "Optional unsubscribe URL generation failed"
        )
        return ""
