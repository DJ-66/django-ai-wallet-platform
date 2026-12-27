import os
from urllib.parse import quote, urlencode
from django.conf import settings
from auctions.capabilities import can_create_events
from auctions.event_visibility import public_event_visibility_q
from auctions.models import Event
from auctions.qr_utils import make_branded_referral_qr
from auctions.wallet_setup import provision_user_wallet
import traceback
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from datetime import timedelta
from django.db import transaction
from django.db.models import F, Q
from django.views.decorators.http import require_POST
from django.contrib.auth import get_user_model
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.shortcuts import get_object_or_404, redirect, render
from django.db.models import Avg, Count
from django.http import HttpResponseBadRequest, HttpResponseForbidden
from django.urls import reverse
from .forms import (
    BusinessListingForm,
    BusinessMediaForm,
    BusinessUpdateForm,
)
from .models import (
    BusinessFan,
    BusinessListing,
    BusinessListingTransfer,
    BusinessRating,
    BusinessMedia,
    BusinessUpdate,
)


def _growth_language(request):
    requested_language = str(
        request.GET.get("lang", "")
    ).strip().lower().split("-")[0]

    if requested_language in {"en", "es", "pt"}:
        return requested_language

    active_language = str(
        translation.get_language() or ""
    ).strip().lower().split("-")[0]

    if active_language in {"en", "es", "pt"}:
        return active_language

    return "en"


def business_detail(request, slug):
    # Match the explicit language behavior of public event views.
    with translation.override(_growth_language(request)):
        return _business_detail(request, slug)


def _business_detail(request, slug):
    business = get_object_or_404(
        BusinessListing.objects.select_related(
            "discovery_hub",
            "owner",
        ),
        slug=slug,
        is_active=True,
    )

    is_fan = False

    if request.user.is_authenticated:
        is_fan = BusinessFan.objects.filter(
            business=business,
            fan=request.user,
        ).exists()

    now = timezone.now()

    featured_update = (
        business.updates
        .filter(
            is_published=True,
            is_featured=True,
            scheduled_for__lte=now,
        )
        .prefetch_related("content_translations")
        .order_by("-created_at")
        .first()
    )

    updates = (
        business.updates
        .filter(
            is_published=True,
            scheduled_for__lte=now,
        )
        .prefetch_related("content_translations")
        .order_by("-is_featured", "-created_at")
    )

    if featured_update:
        updates = updates.exclude(
            pk=featured_update.pk,
        )

    gallery_images = (
        business.media
        .filter(
            is_active=True,
            media_type=BusinessMedia.MEDIA_TYPE_IMAGE,
        )
        .prefetch_related("content_translations")
        .order_by(
            "display_order",
            "-created_at",
        )
    )

    ratings = business.ratings.all()
    if business.owner_id:
        # A previous customer who becomes the owner is excluded from the score.
        ratings = ratings.exclude(user_id=business.owner_id)
    rating_summary = ratings.aggregate(average=Avg("rating"), count=Count("pk"))
    my_rating = None
    if request.user.is_authenticated:
        my_rating = ratings.filter(user=request.user).values_list("rating", flat=True).first()

    fan_count = business.fans.count()
    event_count = business.events.filter(public_event_visibility_q(now)).count()
    update_count = business.updates.filter(
        is_published=True,
        scheduled_for__lte=now,
    ).count()

    return render(
        request,
        "businesses/business_detail.html",
        {
            "business": business,
            "is_fan": is_fan,
            "featured_update": featured_update,
            "updates": updates,
            "gallery_images": gallery_images,
            "rating_average": rating_summary["average"],
            "rating_count": rating_summary["count"],
            "my_rating": my_rating,
            "fan_count": fan_count,
            "event_count": event_count,
            "update_count": update_count,
        },
    )


@login_required
def business_create(request):
    community_slug = request.GET.get("community", "").strip()
    community_business = None

    if community_slug:
        community_business = get_object_or_404(
            BusinessListing,
            slug=community_slug,
            is_claimed=False,
            is_active=True,
        )
    
    if request.method == "POST":
        form = BusinessListingForm(
            request.POST,
            request.FILES,
            instance=community_business,
            is_community_claim=bool(community_business),
            
        )

        if form.is_valid():
            business = form.save(commit=False)
            business.owner = request.user
            # Claimed is the existing internal managed-listing guard.
            # IDBD listings are managed by the creator until acceptance.
            business.is_claimed = True
            business.idbd_created = form.cleaned_data.get("listing_origin") == "idbd"
            business.is_active = True
            business.save()

            if business.idbd_created:
                messages.success(request, _("IDBD listing created. You can transfer it from My Businesses."))
            elif community_business:
                messages.success(
                    request,
                    (
                        f"🎉 Congratulations! {business.name} is now "
                        "your FANZ business listing. Next, publish an "
                        "update, create your first event, and start "
                        "connecting with your community."
                    ),
                )
            else:
                messages.success(
                    request,
                    (
                        f"🎉 Congratulations! {business.name} is now "
                        "live on FANZ. Next, publish an update, create "
                        "your first event, and start connecting with "
                        "your community."
                    ),
                )

            return redirect(
                "businesses:detail",
                slug=business.slug,
            )
    else:
        form = BusinessListingForm(
            instance=community_business,
            is_community_claim=bool(community_business),
            
        )

    return render(
        request,
        "businesses/business_form.html",
        {
            "form": form,
            "community_business": community_business,
        },
    )


@login_required
def toggle_business_fan(request, slug):
    business = get_object_or_404(
        BusinessListing,
        slug=slug,
        is_active=True,
    )

    fan_relationship, created = BusinessFan.objects.get_or_create(
        business=business,
        fan=request.user,
    )

    if created:
        messages.success(
            request,
            f"⭐ You are now a fan of {business.name}!",
        )
    else:
        fan_relationship.delete()
        messages.success(
            request,
            f"You are no longer a fan of {business.name}.",
        )

    return redirect("businesses:detail", slug=business.slug)

@login_required
def my_businesses(request):
    businesses = (
        BusinessListing.objects
        .filter(
            owner=request.user,
            is_active=True,
        )
        .annotate(
            fan_count=Count(
                "fans",
                distinct=True,
            ),
            event_count=Count(
                "events",
                filter=Q(events__in=Event.objects.filter(public_event_visibility_q())),
                distinct=True,
            ),
            update_count=Count(
                "updates",
                distinct=True,
            ),
        )
        .order_by("name")
    )

    return render(
        request,
        "businesses/my_businesses.html",
        {
            "businesses": businesses,
            "user_can_create_events": can_create_events(request.user),
            "incoming_transfers": BusinessListingTransfer.objects.filter(
                recipient=request.user, status=BusinessListingTransfer.PENDING,
                business__idbd_created=True, business__is_active=True,
                business__owner_id=F("sender_id"),
            ).select_related("business", "sender"),
        },
    )

@login_required
def grow_business(request, slug):
    business = get_object_or_404(
        BusinessListing,
        slug=slug,
        owner=request.user,
        is_active=True,
    )

    growth_language = _growth_language(request)
    request.LANGUAGE_CODE = growth_language

    wallet = provision_user_wallet(request.user)

    referral_query = urlencode(
    {
        "ref": wallet.referral_code,
        "business": business.slug,
    }
    )

    referral_url = (
        f"{request.scheme}://{request.get_host()}"
        f"/auctions/signup/?{referral_query}"
    )

    referral_qr_filename = (
        f"qr_codes/business_ref_"
        f"{business.pk}_{wallet.referral_code}.png"
    )

    referral_qr_path = os.path.join(
        settings.MEDIA_ROOT,
        referral_qr_filename,
    )

    os.makedirs(
        os.path.dirname(referral_qr_path),
        exist_ok=True,
    )

    expected_qr_url = referral_url

    regenerate_qr = not os.path.exists(referral_qr_path)

    if not regenerate_qr:
        # Regenerate when the campaign URL has changed.
        # The current implementation safely overwrites the image
        # whenever this Growth Center is loaded.
        regenerate_qr = True

    if regenerate_qr:
        qr_image = make_branded_referral_qr(
            expected_qr_url
        )
        qr_image.save(referral_qr_path)

    referral_qr_version = int(
        os.path.getmtime(referral_qr_path)
    )

    referral_qr_url = (
        f"{settings.MEDIA_URL}{referral_qr_filename}"
        f"?v={referral_qr_version}"
    )

    with translation.override(growth_language):
        whatsapp_message = (
            f"{business.name}\n\n"
            f"{_('Join our FANZ community today')}\n\n"
            f"{_('And we both get 50 FREE Credits!')}\n\n"
            f"{_('Tap the link to get started')}\n\n"
            f"{referral_url}"
        )

        whatsapp_share_url = (
            "https://wa.me/?text="
            f"{quote(whatsapp_message)}"
        )

        context = {
            "business": business,
            "wallet": wallet,
            "growth_language": growth_language,
            "LANGUAGE_CODE": growth_language,
            "referral_url": referral_url,
            "referral_qr_url": referral_qr_url,
            "whatsapp_message": whatsapp_message,
            "whatsapp_share_url": whatsapp_share_url,
        }

        return render(
            request,
            "businesses/grow_business.html",
            context,
        )


@login_required
@require_POST
@transaction.atomic
def business_delete(request, slug):
    business = get_object_or_404(
        BusinessListing.objects.select_for_update(),
        slug=slug,
        owner=request.user,
        is_active=True,
    )

    language = _growth_language(request)

    if business.transfers.filter(
        status=BusinessListingTransfer.PENDING
    ).exists():
        messages.error(request, {
            "en": "Resolve the pending business transfer before deletion.",
            "es": "Resuelve la transferencia pendiente antes de eliminar el negocio.",
            "pt": "Resolva a transferência pendente antes de excluir a empresa.",
        }[language])
        return redirect("businesses:my_businesses")

    business.is_active = False
    business.save(update_fields=["is_active"])

    messages.success(request, {
        "en": "Your business listing was removed.",
        "es": "Tu negocio fue eliminado del listado público.",
        "pt": "Sua empresa foi removida da listagem pública.",
    }[language])

    return redirect("businesses:my_businesses")


@login_required
@transaction.atomic
def business_edit(request, slug):
    business = get_object_or_404(
        BusinessListing.objects.select_for_update(),
        slug=slug,
        owner=request.user,
        is_active=True,
    )

    if request.method == "POST":
        form = BusinessListingForm(
            request.POST,
            request.FILES,
            instance=business,
            is_edit=True,
        )

        if form.is_valid():
            business = form.save()

            messages.success(
                request,
                "Your business was updated successfully.",
            )

            return redirect(
                "businesses:detail",
                slug=business.slug,
            )
    else:
        form = BusinessListingForm(
            instance=business,
            is_edit=True,
        )

    return render(
        request,
        "businesses/business_form.html",
        {
            "form": form,
            "business": business,
            "is_edit": True,
        },
    )


@login_required
@transaction.atomic
def publish_business_update(request, slug):
    business = get_object_or_404(
        BusinessListing.objects.select_for_update(),
        slug=slug,
        owner=request.user,
        is_active=True,
    )

    if request.method == "POST":
        form = BusinessUpdateForm(
            request.POST,
            request.FILES,
        )

        if form.is_valid():
            update = form.save(commit=False)

            update.business = business
            update.author = request.user
            update.is_published = True

            now = timezone.now()
            release_interval = timedelta(hours=24)

            latest_queued_update = (
                BusinessUpdate.objects
                .filter(
                    business=business,
                    is_published=True,
                    scheduled_for__isnull=False,
                )
                .order_by("-scheduled_for")
                .first()
            )


            if latest_queued_update:
                next_available_time = (
                    latest_queued_update.scheduled_for
                    + release_interval
                )

                update.scheduled_for = max(
                    now,
                    next_available_time,
                )
            else:
                update.scheduled_for = now

            is_released_now = update.scheduled_for <= now

            if update.is_featured and is_released_now:
                BusinessUpdate.objects.filter(
                    business=business,
                    is_featured=True,
                ).update(is_featured=False)

            elif update.is_featured:
                update.is_featured = False

            update.save()

            if is_released_now:
                messages.success(
                    request,
                    "Business update published successfully.",
            )
            else:
                messages.success(
                    request,
                    (
                        "Business update saved and scheduled for "
                        f"{timezone.localtime(update.scheduled_for):%b %d, %Y at %I:%M %p}."
                    ),
                )

            return redirect(
                "businesses:detail",
                slug=business.slug,
            )
    else:
        form = BusinessUpdateForm()

    return render(
        request,
        "businesses/business_update_form.html",
        {
            "business": business,
            "form": form,
        },
    )


@login_required
@transaction.atomic
def delete_business_update(request, slug, update_id):
    business = get_object_or_404(
        BusinessListing.objects.select_for_update(),
        slug=slug,
        owner=request.user,
    )

    if request.method != "POST":
        return redirect(
            "businesses:detail",
            slug=business.slug,
        )

    update = get_object_or_404(
        BusinessUpdate,
        pk=update_id,
        business=business,
    )

    was_featured = update.is_featured

    update.delete()

    messages.success(
        request,
        "Business update deleted.",
    )

    return redirect(
        "businesses:detail",
        slug=business.slug,
    )


@login_required
@transaction.atomic
def upload_business_media(request, slug):
    business = get_object_or_404(
        BusinessListing.objects.select_for_update(),
        slug=slug,
        owner=request.user,
        is_active=True,
    )

    current_media_count = business.media.filter(
        is_active=True,
    ).count()

    remaining_slots = max(
        0,
        16 - current_media_count,
    )

    max_upload_count = min(
        8,
        remaining_slots,
    )

    if request.method == "POST":
        form = BusinessMediaForm(
            request.POST,
            request.FILES,
        )

        if form.is_valid():
            images = form.cleaned_data["images"]

            if len(images) > remaining_slots:
                form.add_error(
                    "images",
                    (
                        f"This gallery has room for only "
                        f"{remaining_slots} more media item"
                        f"{'s' if remaining_slots != 1 else ''}. "
                        "A business gallery may contain a maximum "
                        "of 16 active images or videos."
                    ),
                )
            else:
                existing_max_order = (
                    business.media
                    .order_by("-display_order")
                    .values_list(
                        "display_order",
                        flat=True,
                    )
                    .first()
                )

                next_order = (
                    existing_max_order + 1
                    if existing_max_order is not None
                    else 0
                )

                for offset, image in enumerate(images):
                    BusinessMedia.objects.create(
                        business=business,
                        media_type=BusinessMedia.MEDIA_TYPE_IMAGE,
                        image=image,
                        caption="",
                        display_order=next_order + offset,
                        is_active=True,
                    )

                image_count = len(images)

                messages.success(
                    request,
                    (
                        f"{image_count} gallery image"
                        f"{'s' if image_count != 1 else ''} "
                        "uploaded successfully."
                    ),
                )

                return redirect(
                    "businesses:detail",
                    slug=business.slug,
                )
    else:
        form = BusinessMediaForm()

    return render(
        request,
        "businesses/business_media_form.html",
        {
            "business": business,
            "form": form,
            "current_media_count": current_media_count,
            "remaining_slots": remaining_slots,
            "max_upload_count": max_upload_count,
        },
    )


@login_required
@transaction.atomic
def delete_business_media(request, slug):
    business = get_object_or_404(
        BusinessListing.objects.select_for_update(),
        slug=slug,
        owner=request.user,
        is_active=True,
    )

    if request.method != "POST":
        return redirect(
            "businesses:detail",
            slug=business.slug,
        )

    selected_ids = request.POST.getlist("media_ids")

    if not selected_ids:
        messages.warning(
            request,
            "Select at least one gallery image to delete.",
        )
        return redirect(
            "businesses:detail",
            slug=business.slug,
        )

    media_items = BusinessMedia.objects.filter(
        business=business,
        is_active=True,
        pk__in=selected_ids,
    )

    deleted_count = media_items.count()
    media_items.delete()

    messages.success(
        request,
        (
            f"{deleted_count} gallery image"
            f"{'s' if deleted_count != 1 else ''} deleted."
        ),
    )

    return redirect(
        "businesses:detail",
        slug=business.slug,
    )


@login_required
def transfer_business(request, slug):
    business = get_object_or_404(
        BusinessListing, slug=slug, owner=request.user,
        idbd_created=True, is_active=True,
    )
    pending = business.transfers.filter(status=BusinessListingTransfer.PENDING).select_related("recipient").first()
    return render(request, "businesses/transfer_business.html", {
        "business": business, "pending": pending,
    })


@login_required
@require_POST
@transaction.atomic
def request_business_transfer(request, slug):
    business = get_object_or_404(
        BusinessListing.objects.select_for_update(),
        slug=slug, owner=request.user, idbd_created=True, is_active=True,
    )
    username = request.POST.get("recipient", "").strip().removeprefix("@")
    recipient = get_user_model().objects.filter(username=username, is_active=True).first()
    if recipient is None or recipient.pk == request.user.pk:
        messages.error(request, _("Choose another active FANZ account."))
    elif business.transfers.filter(status=BusinessListingTransfer.PENDING).exists():
        messages.error(request, _("Cancel the existing transfer first."))
    else:
        BusinessListingTransfer.objects.create(
            business=business, sender=request.user, recipient=recipient,
        )
        messages.success(request, _("Transfer sent. The recipient can accept in My Businesses."))
    return redirect("businesses:transfer", slug=business.slug)


@login_required
@require_POST
@transaction.atomic
def resolve_business_transfer(request, slug, transfer_id):
    # Always lock listing before the pending transfer, including cancellation.
    business = get_object_or_404(
        BusinessListing.objects.select_for_update(), slug=slug,
        idbd_created=True, is_active=True, owner__isnull=False,
    )
    transfer = get_object_or_404(
        BusinessListingTransfer.objects.select_for_update(),
        pk=transfer_id, business=business, status=BusinessListingTransfer.PENDING,
        sender_id=business.owner_id,
    )
    action = request.POST.get("action")
    if action == "cancel" and request.user.pk == transfer.sender_id:
        transfer.status = BusinessListingTransfer.CANCELLED
    elif request.user.pk == transfer.recipient_id and action in {"accept", "decline"}:
        if action == "accept":
            if request.POST.get("authorized") != "yes":
                messages.error(request, _("Confirm that you are authorized to manage this business."))
                return redirect("businesses:my_businesses")
            business.owner = request.user
            business.is_claimed = True
            business.idbd_created = False
            business.save(update_fields=["owner", "is_claimed", "idbd_created", "updated_at"])
            transfer.status = BusinessListingTransfer.ACCEPTED
        else:
            transfer.status = BusinessListingTransfer.DECLINED
    else:
        from django.http import Http404
        raise Http404
    transfer.resolved_at = timezone.now()
    transfer.save(update_fields=["status", "resolved_at"])
    messages.success(request, _("Business transfer updated."))
    return redirect("businesses:my_businesses")


@login_required
@require_POST
@transaction.atomic
def rate_business(request, slug):
    business = get_object_or_404(
        BusinessListing.objects.select_for_update(), slug=slug, is_active=True,
    )
    rating = request.POST.get("rating", "")
    if rating not in {"0", "1", "2", "3", "4", "5"}:
        return HttpResponseBadRequest(_("Invalid rating."))
    if rating == "0":
        BusinessRating.objects.filter(business=business, user=request.user).delete()
    elif business.owner_id == request.user.pk:
        return HttpResponseForbidden(_("You cannot rate your own business."))
    else:
        BusinessRating.objects.update_or_create(
            business=business, user=request.user, defaults={"rating": int(rating)},
        )
    return redirect(reverse("businesses:detail", args=[business.slug]) + "#business-ratings")
