from django.contrib.auth import get_user_model
from django.core import signing
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from .email_preferences import SALT
from .models import UserProfile


@require_http_methods(["GET", "POST"])
def email_unsubscribe(request, token):
    context = {"valid": False, "completed": False}

    try:
        data = signing.loads(token, salt=SALT)

        user = get_user_model().objects.get(
            pk=data["uid"],
            email=data["email"],
        )

    except (
        signing.BadSignature,
        get_user_model().DoesNotExist,
        KeyError,
        TypeError,
        ValueError,
    ):
        return render(
            request,
            "emails/unsubscribe.html",
            context,
            status=400,
        )

    context["valid"] = True

    if request.method == "POST":
        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile.email_notifications_enabled = False
        profile.save(update_fields=["email_notifications_enabled"])
        context["completed"] = True

    return render(
        request,
        "emails/unsubscribe.html",
        context,
    )
