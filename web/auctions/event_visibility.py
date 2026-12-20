"""Shared public visibility and occurrence ordering for FANZ events."""

from django.db.models import (
    Case, DateTimeField, F, Q, Value, When,
)
from django.utils import timezone


def _public_base():
    return (
        Q(is_published=True)
        & Q(is_cancelled=False)
        & (Q(business__isnull=True) | Q(business__is_active=True))
    )


def _one_time_visible(now):
    return Q(recurrence_frequency="once") & (
        Q(end_at__gt=now)
        | Q(end_at__isnull=True, start_at__gt=now)
    )


def _recurring_occurrences(queryset, now):
    result = {}

    rows = (
        queryset.filter(_public_base())
        .exclude(recurrence_frequency="once")
        .only(
            "pk",
            "start_at",
            "end_at",
            "recurrence_frequency",
            "recurrence_weekdays",
            "recurrence_until",
            "recurrence_timezone",
            "recurrence_skipped_dates",
            "business_id",
            "creator_id",
        )
    )

    # Discard joins inherited from callers before deferring fields.
    rows = rows.select_related(None).prefetch_related(None)

    for event in rows.iterator(chunk_size=128):
        occurrence = event.next_scheduled_occurrence(now)

        if occurrence is not None:
            result[event.pk] = occurrence

    return result


def public_event_visibility_q(now=None):
    from .models import Event

    now = now or timezone.now()

    recurring = _recurring_occurrences(
        Event.objects.all(), now
    )

    return _public_base() & (
        _one_time_visible(now)
        | Q(pk__in=list(recurring))
    )


def public_event_queryset(queryset=None, now=None):
    from .models import Event

    now = now or timezone.now()

    if queryset is None:
        queryset = Event.objects.all()

    recurring = _recurring_occurrences(queryset, now)

    return (
        queryset.filter(
            _public_base() & (
                _one_time_visible(now)
                | Q(pk__in=list(recurring))
            )
        )
        .annotate(
            occurrence_start_at=Case(
                *[
                    When(
                        pk=pk,
                        then=Value(occurrence.start_at),
                    )
                    for pk, occurrence in recurring.items()
                ],
                default=F("start_at"),
                output_field=DateTimeField(),
            )
        )
        .order_by("occurrence_start_at", "pk")
    )
