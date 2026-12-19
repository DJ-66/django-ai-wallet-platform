from functools import wraps

from django.utils import translation
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from businesses.models import BusinessListing
from .capabilities import EVENT_CREDIT_THRESHOLD, can_create_events
from .event_visibility import public_event_visibility_q
from .forms import EventForm
from .models import Event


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
        Event.objects.filter(public_event_visibility_q())
        .select_related(
            "creator",
            "business",
        )
        .prefetch_related("content_translations")
        .order_by("start_at")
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

    return render(
        request,
        "auctions/events/event_detail.html",
        {
            "event": event,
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
        Event,
        id=event_id,
        creator=request.user,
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
        Event,
        id=event_id,
        creator=request.user,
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
