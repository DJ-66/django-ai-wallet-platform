"""Customer-facing public AutoPoster dashboard."""

import logging

from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.paginator import Paginator
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from auctions.forms_autopost_public import (
    PublicAutoPostForm,
    PublicAutoPostMediaForm,
    PublicAutoPostMediaStateForm,
)
from auctions.platform_media_services import save_platform_media
from auctions.models import (
    AutoPostConfiguration,
    BidWallet,
    PlatformMediaAsset,
)
from auctions.ai_services.autopost_entitlements import (
    has_active_autopost_entitlement,
)
from auctions.ai_services.autopost_public_enrollment import (
    public_enrollment_enabled,
    check_customer_eligibility,
    enroll_public_autopost,
    pause_public_autopost,
)
from auctions.ai_services.autopost_publication_billing import (
    BillingConfigurationError,
    publication_fee,
)


logger = logging.getLogger(__name__)


def should_use_public_dashboard(account):
    if AutoPostConfiguration.objects.filter(
        account=account,
        billing_mode=AutoPostConfiguration.BILLING_PAY_PER_POST,
    ).exists():
        return True

    if not public_enrollment_enabled():
        return False

    return not has_active_autopost_entitlement(
        account_id=account.pk,
    )


@login_required
@require_http_methods(["GET", "POST"])
@csrf_protect
def public_autoposter_dashboard(request):
    account = request.user

    if not account.is_active:
        return HttpResponseForbidden(_("Activate your FANZ account first."))

    config = AutoPostConfiguration.objects.filter(
        account=account,
    ).first()

    public_config = (
        config
        if config and config.billing_mode == "pay_per_post"
        else None
    )

    enrollment_open = public_enrollment_enabled()

    if not enrollment_open and public_config is None:
        return HttpResponseForbidden(_("AutoPoster activation is coming soon."))

    eligible = enrollment_open

    if eligible:
        try:
            check_customer_eligibility(account)

            if config and public_config is None:
                raise ValidationError("Legacy configuration.")

        except ValidationError:
            eligible = False

        except (BillingConfigurationError, OSError, ValueError):
            logger.exception("Public AutoPoster eligibility unavailable")
            eligible = False

    initial = {}

    if public_config:
        initial = {
            "personality": public_config.personality,
            "approved_hashtags": ", ".join(
                public_config.approved_hashtags
            ),
            "cta_every": public_config.cta_every,
            "enabled_campaigns": public_config.enabled_campaigns,
            "custom_cta_title": public_config.custom_cta_title,
            "custom_cta_url": public_config.custom_cta_url,
        }

    form = PublicAutoPostForm(initial=initial)
    media_form = PublicAutoPostMediaForm()

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "pause":
            pause_public_autopost(account_id=account.pk)
            return redirect("autopost_subscription")

        if not eligible:
            return HttpResponseForbidden(_("AutoPoster action unavailable."))

        if action == "upload":
            media_form = PublicAutoPostMediaForm(
                request.POST,
                request.FILES,
            )

            if media_form.is_valid():
                created, duplicates = save_platform_media(
                    account,
                    media_form.cleaned_data["images"],
                )

                messages.success(
                    request,
                    _(
                        "Uploaded %(created)d images. "
                        "%(duplicates)d duplicates skipped."
                    ) % {
                        "created": created,
                        "duplicates": duplicates,
                    },
                )

                return redirect("autopost_subscription")

        elif action == "media_state":
            state_form = PublicAutoPostMediaStateForm(request.POST)

            if not state_form.is_valid():
                return HttpResponseForbidden(
                    _("Invalid image selection.")
                )

            with transaction.atomic():
                # Serialize with publication finalization when
                # this account already has a configuration.
                AutoPostConfiguration.objects.select_for_update().filter(
                    account=account,
                ).first()

                asset = get_object_or_404(
                    PlatformMediaAsset.objects.select_for_update(),
                    pk=state_form.cleaned_data["asset_id"],
                    account=account,
                )

                asset.is_active = (
                    state_form.cleaned_data["state"] == "activate"
                )

                asset.save(update_fields=["is_active"])

            messages.success(
                request,
                _("Image status updated."),
            )

            return redirect("autopost_subscription")

        elif action == "enroll":
            form = PublicAutoPostForm(request.POST)

            if form.is_valid():
                try:
                    enroll_public_autopost(
                        account_id=account.pk,
                        **form.cleaned_data,
                    )

                    request.session[
                        "autopost_clear_draft_account"
                    ] = account.pk

                    return redirect("autopost_subscription")

                except (ValidationError, BillingConfigurationError) as exc:
                    if getattr(exc, "code", None) == "public_media_required":
                        form.add_error(
                            None,
                            _("Upload and activate at least one image before enabling AutoPoster."),
                        )
                    else:
                        form.add_error(
                            None,
                            _("AutoPoster settings could not be saved. Check your settings and try again."),
                        )

        else:
            return HttpResponseForbidden(_("AutoPoster action unavailable."))

    balance = (
        BidWallet.objects.filter(user=account)
        .values_list("credits", flat=True)
        .first()
    )

    with transaction.atomic():
        fee = publication_fee(account)

    owned_assets = PlatformMediaAsset.objects.filter(
        account=account,
    ).order_by("display_order", "pk")

    media_count = (
        owned_assets.filter(is_active=True)
        .exclude(image="")
        .count()
    )

    activation_needs_image = (
        (
            public_config is None
            or not public_config.enabled
            or public_config.pay_per_post_authorized_at is None
        )
        and media_count == 0
    )

    media_page = Paginator(
        owned_assets,
        24,
    ).get_page(request.GET.get("page"))

    clear_draft = False

    if request.method == "GET":
        clear_draft = (
            request.session.pop(
                "autopost_clear_draft_account",
                None,
            ) == account.pk
        )

    response = render(
        request,
        "auctions/autopost_public_dashboard.html",
        {
            "config": public_config,
            "form": form,
            "clear_draft": clear_draft,
            "eligible": eligible,
            "enrollment_open": enrollment_open,
            "balance": balance if balance is not None else 0,
            "fee": fee,
            "media_count": media_count,
            "activation_needs_image": activation_needs_image,
            "media_form": media_form,
            "media_page": media_page,
            "total_media_count": media_page.paginator.count,
        },
    )

    response["Cache-Control"] = "private, no-store"
    return response
