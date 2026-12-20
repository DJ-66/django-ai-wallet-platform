"""Shared authorization rules for event management."""

from django.db.models import Q


def manageable_events(user):
    from .models import Event

    if not user.is_authenticated:
        return Event.objects.none()

    return Event.objects.filter(
        Q(creator=user, business__isnull=True)
        | Q(business__owner=user, business__is_active=True)
    )


def can_manage_event(user, event):
    if not user.is_authenticated:
        return False

    if event.business_id:
        return (
            event.business.is_active
            and event.business.owner_id == user.pk
        )

    return event.creator_id == user.pk
