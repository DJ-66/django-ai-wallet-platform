from uuid import uuid4

from django.conf import settings
from django.http import HttpResponseForbidden

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.shortcuts import render, redirect
from django.views.decorators.http import require_http_methods
from django.views.decorators.csrf import csrf_protect

from auctions.ai_services.autopost_billing import (
    SUBSCRIPTION_PRICE,
    SUBSCRIPTION_DURATION,
    purchase_autopost_subscription,
)
from auctions.ai_services.autopost_entitlements import (
    has_active_autopost_entitlement,
)
from auctions.models import BidWallet



from auctions.views_autopost_public import (
    public_autoposter_dashboard,
    should_use_public_dashboard,
)


TOKEN_SALT = "fanz.autopost.purchase.v1"


@login_required
@require_http_methods(["GET", "POST"])
@csrf_protect
def autopost_subscription(request):

    if should_use_public_dashboard(request.user):
        return public_autoposter_dashboard(request)


    if not getattr(settings, "AUTOPOST_COMMERCIAL_ENABLED", False):
        return HttpResponseForbidden(
            "AutoPost Pro activation is coming soon."
        )

    account = request.user
    error = ""
    purchased = False

    if request.method == "POST":
        try:
            payload = signing.loads(
                request.POST.get("purchase_token", ""),
                salt=TOKEN_SALT,
                max_age=900,
            )

            if (
                payload["account"] != account.pk
                or request.POST.get("confirm") != "yes"
            ):
                raise ValidationError("Confirmation required.")

            entitlement, created = purchase_autopost_subscription(
                account=account,
                period_key=payload["period"],
            )

            return redirect("autopost_subscription")

        except (
            signing.BadSignature,
            ValidationError,
            BidWallet.DoesNotExist,
            KeyError,
        ):
            error = "purchase_failed"

    active = has_active_autopost_entitlement(
        account_id=account.pk
    )

    balance = BidWallet.objects.filter(
        user=account
    ).values_list("credits", flat=True).first()

    token = signing.dumps(
        {
            "account": account.pk,
            "period": uuid4().hex,
        },
        salt=TOKEN_SALT,
    )

    response = render(
        request,
        "auctions/autopost_subscription.html",
        {
            "active": active,
            "balance": balance if balance is not None else 0,
            "price": SUBSCRIPTION_PRICE,
            "duration": SUBSCRIPTION_DURATION.days,
            "purchase_token": token,
            "purchase_error": error,
        },
    )

    response["Cache-Control"] = "private, no-store"
    return response


@login_required
@require_http_methods(["GET", "POST"])
@csrf_protect
def autopost_configuration(request):

    if should_use_public_dashboard(request.user):
        return redirect("autopost_subscription")

    from auctions.forms_autopost import AutoPostConfigurationForm
    from auctions.models import (
        AutoPostConfiguration,
        PlatformMediaAsset,
    )
    from django.db import transaction

    if not getattr(settings, "AUTOPOST_COMMERCIAL_ENABLED", False):
        return HttpResponseForbidden(
            "AutoPost Pro activation is coming soon."
        )

    account = request.user

    if not has_active_autopost_entitlement(account_id=account.pk):
        return redirect("autopost_subscription")

    saved = request.GET.get("saved") == "1"

    if request.method == "POST":
        with transaction.atomic():
            config, _ = (
                AutoPostConfiguration.objects
                .select_for_update()
                .get_or_create(account=account)
            )

            form = AutoPostConfigurationForm(
                request.POST,
                instance=config,
            )

            if form.is_valid():
                form.save()

                from django.urls import reverse

                return redirect(
                    reverse("autopost_configuration") + "?saved=1"
                )
    else:
        config = AutoPostConfiguration.objects.filter(
            account=account
        ).first()

        if config is None:
            config = AutoPostConfiguration(account=account)

        form = AutoPostConfigurationForm(instance=config)

    assets = PlatformMediaAsset.objects.filter(
        account=account,
        is_active=True,
    )

    response = render(
        request,
        "auctions/autopost_configuration.html",
        {
            "form": form,
            "config": config,
            "media_count": assets.count(),
            "saved": saved,
        },
    )

    response["Cache-Control"] = "private, no-store"
    return response
