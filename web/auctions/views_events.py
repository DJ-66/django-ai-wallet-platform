from functools import wraps

from django.utils import translation
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from businesses.models import BusinessListing
from .capabilities import EVENT_CREDIT_THRESHOLD, can_create_events
from .event_visibility import (
    public_event_visibility_q,
    public_event_queryset,
)
from .forms import EventForm
from .event_permissions import manageable_events, can_manage_event
from .models import Event, EventComment


def _event_language(view):
    @wraps(view)
    def localized(request, *args, **kwargs):
        language = request.GET.get("lang") or getattr(request, "LANGUAGE_CODE", "en") or "en"
        language = language.lower().split("-")[0]
        with translation.override(language if language in {"en", "es", "pt"} else "en"):
            return view(request, *args, **kwargs)

    return localized


@_event_language
def event_list(request):
    events = (
        public_event_queryset()
        .select_related(
            "creator",
            "business",
        )
        .prefetch_related("content_translations")
        .order_by("occurrence_start_at", "pk")
    )

    business_slug = request.GET.get("business")

    selected_business = None

    if business_slug:
        selected_business = get_object_or_404(
            BusinessListing,
            slug=business_slug,
            is_active=True,
        )

        events = events.filter(
            business=selected_business,
        )

    user_can_create_events = (
        request.user.is_authenticated
        and can_create_events(request.user)
    )

    return render(
        request,
        "auctions/events/event_list.html",
        {
            "events": events,
            "selected_business": selected_business,
            "user_can_create_events": user_can_create_events,
        },
    )


@_event_language
def event_detail(request, event_id):
    event = get_object_or_404(
        Event.objects.select_related(
            "creator",
            "business",
        ).exclude(business__is_active=False),
        id=event_id,
        is_published=True,
        is_cancelled=False,
    )

    business = event.business

    fan_count = 0
    event_count = 0
    update_count = 0

    if business:
        fan_count = business.fans.count()
        event_count = business.events.filter(public_event_visibility_q()).count()
        update_count = business.updates.filter(
            is_published=True,
        ).count()


    comments = None

    if event.discussion_enabled:
        comments = Paginator(
            event.comments.filter(
                deleted_at__isnull=True,
            ).select_related(
                "user__profile",
                "parent__user",
            ).order_by("-created_at", "-pk"),
            25,
        ).get_page(request.GET.get("comments_page"))

    return render(
        request,
        "auctions/events/event_detail.html",
        {
            "event": event,
            "comments": comments,
            "event_manager": can_manage_event(request.user, event),
            "fan_count": fan_count,
            "event_count": event_count,
            "update_count": update_count,
        },
    )


@login_required
@_event_language
def create_event(request):
    language = translation.get_language()
    if not can_create_events(request.user):
        messages.error(
            request,
            translation.gettext(
                "You need at least %(minimum)s FANZ credits to create an event."
            ) % {"minimum": EVENT_CREDIT_THRESHOLD},
        )
        return redirect("wallet")

    if request.method == "POST":
        form = EventForm(
            request.POST,
            request.FILES,
            user=request.user,
        )

        if form.is_valid():
            event = form.save(commit=False)
            event.creator = request.user
            event.save()

            messages.success(
                request,
                translation.gettext("Your event was created successfully."),
            )
            return redirect(
                "public_profile",
                username=request.user.username,
            )
    else:
        initial = {}

        business_id = request.GET.get("business")

        if business_id:
            initial["business"] = business_id

        form = EventForm(
            user=request.user,
            initial=initial,
        )

    return render(
        request,
        "auctions/events/event_form.html",
        {
            "form": form,
            "language": language,
        },
    )


@login_required
@_event_language
def edit_event(request, event_id):
    event = get_object_or_404(
        manageable_events(request.user),
        id=event_id,
    )

    if request.method == "POST":
        form = EventForm(
            request.POST,
            request.FILES,
            instance=event,
            user=request.user,
        )

        if form.is_valid():
            form.save()

            messages.success(
                request,
                translation.gettext("Your event was updated successfully."),
            )

            return redirect(
                "event_detail",
                event_id=event.id,
            )
    else:
        form = EventForm(
            instance=event,
            user=request.user,
        )

    return render(
        request,
        "auctions/events/event_form.html",
        {
            "form": form,
            "event": event,
            "is_edit": True,
            "language": translation.get_language(),
        },
    )


@login_required
@_event_language
def delete_event(request, event_id):
    event = get_object_or_404(
        manageable_events(request.user),
        id=event_id,
    )

    if request.method != "POST":
        return redirect(
            "event_detail",
            event_id=event.id,
        )

    event.delete()

    messages.success(
        request,
        translation.gettext("Your event was deleted successfully."),
    )

    return redirect("event_list")


def _discussion_redirect(event):
    language = translation.get_language() or "en"

    url = reverse(
        "event_detail",
        kwargs={"event_id": event.pk},
    )

    return redirect(
        f"{url}?lang={language}#community-discussion"
    )


@login_required
@require_POST
@_event_language
@transaction.atomic
def add_event_comment(request, event_id):
    event = get_object_or_404(
        Event.objects.select_for_update(),
        pk=event_id,
    )

    if (
        not request.user.is_active
        or not event.is_published
        or event.is_cancelled
        or not event.discussion_enabled
        or (event.business_id and not event.business.is_active)
    ):
        raise Http404

    content = request.POST.get("content", "").strip()

    if not content or len(content) > 1000:
        return HttpResponseBadRequest(
            "Comments must contain 1–1000 characters."
        )

    parent = None
    parent_id = request.POST.get("parent_id", "").strip()

    if parent_id:
        if (
            not parent_id.isascii()
            or not parent_id.isdigit()
            or len(parent_id) > 18
        ):
            return HttpResponseBadRequest("Invalid reply")

        parent = get_object_or_404(
            EventComment,
            pk=int(parent_id),
            event=event,
            deleted_at__isnull=True,
        )

    EventComment.objects.create(
        event=event,
        user=request.user,
        content=content,
        parent=parent,
    )

    return _discussion_redirect(event)


@login_required
@require_POST
@_event_language
@transaction.atomic
def delete_event_comment(request, event_id, comment_id):
    event = get_object_or_404(
        Event.objects.select_for_update(),
        pk=event_id,
    )

    comment = get_object_or_404(
        EventComment.objects.select_for_update(),
        pk=comment_id,
        event=event,
    )

    if (
        not request.user.is_active
        or (
            comment.user_id != request.user.pk
            and not can_manage_event(request.user, event)
        )
    ):
        raise Http404

    if comment.deleted_at is None:
        comment.deleted_at = timezone.now()
        comment.content = ""
        comment.save(
            update_fields=["deleted_at", "content"]
        )

    return _discussion_redirect(event)


@login_required
@require_POST
@_event_language
@transaction.atomic
def skip_event_occurrence(request, event_id):
    from zoneinfo import ZoneInfo

    event = get_object_or_404(
        manageable_events(request.user).select_for_update(
            of=("self",),
        ),
        pk=event_id,
    )

    if (
        event.recurrence_frequency == "once"
        or event.is_cancelled
        or not event.is_published
    ):
        return HttpResponseBadRequest("Event is not recurring")

    occurrence = event.next_scheduled_occurrence()

    if occurrence is None:
        return HttpResponseBadRequest("No upcoming occurrence")

    local_date = occurrence.start_at.astimezone(
        ZoneInfo(event.recurrence_timezone)
    ).date().isoformat()

    if request.POST.get("occurrence_date") != local_date:
        return HttpResponseBadRequest(
            "The occurrence has changed. Refresh the event page."
        )

    dates = list(event.recurrence_skipped_dates)

    if local_date not in dates:
        dates.append(local_date)

        event.recurrence_skipped_dates = dates
        event.save(
            update_fields=[
                "recurrence_skipped_dates",
                "updated_at",
            ],
        )

    messages.success(
        request,
        translation.gettext(
            "This occurrence was cancelled. Future occurrences remain scheduled."
        ),
    )

    return redirect(
        "event_detail",
        event_id=event.pk,
    )
