"""Bounded, continuous scheduling for public AutoPost accounts."""

import logging

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from auctions.ai_services.autopost_public_payments import (
    validate_public_authorization,
)
from auctions.ai_services.autopost_publication_billing import (
    publication_fee,
    InsufficientPublicationCredits,
    BillingConfigurationError,
)
from auctions.ai_services.autopost_reservations import reserve_autopost
from auctions.ai_services.autopost_finalization import publish_ready_autopost
from auctions.models import (
    AutoPostConfiguration,
    AutoPostPublication,
    BidWallet,
    ScheduledPublication,
)


logger = logging.getLogger(__name__)

RECHECK = timedelta(minutes=5)
INTERVAL = timedelta(hours=24)

from auctions.ai_services.autopost_public_policy import (
    legacy_creator_accounts,
    public_pending_filter,
    public_terminal_failure_filter,
)


def schedule_public_autoposts(*, limit=20):
    """Schedule a bounded batch of eligible public accounts."""

    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Scheduler limit must be between 1 and 100.")

    now = timezone.now()
    legacy_accounts = legacy_creator_accounts()

    pending = AutoPostPublication.objects.filter(
        public_pending_filter(),
        configuration_id=OuterRef("pk"),
    )

    candidate_ids = list(
        AutoPostConfiguration.objects.filter(
            enabled=True,
            billing_mode="pay_per_post",
            account__is_active=True,
            pay_per_post_authorized_at__lte=now,
            interval_hours=24,
        )
        .filter(
            Q(public_next_check_at__isnull=True)
            | Q(public_next_check_at__lte=now)
        )
        .alias(has_pending=Exists(pending))
        .filter(has_pending=False)
        .order_by(
            F("public_next_check_at").asc(nulls_first=True),
            "pk",
        )
        .values_list("pk", flat=True)[:limit]
    )

    result = {
        "considered": 0,
        "reserved": 0,
        "waiting": 0,
        "skipped": 0,
    }

    for config_id in candidate_ids:

        with transaction.atomic():
            config = (
                AutoPostConfiguration.objects
                .select_for_update(skip_locked=True, of=("self",))
                .select_related("account")
                .filter(pk=config_id)
                .first()
            )

            if config is None:
                result["skipped"] += 1
                continue

            now = timezone.now()

            if (
                config.public_next_check_at is not None
                and config.public_next_check_at > now
            ):
                result["skipped"] += 1
                continue

            if config.publications.filter(public_pending_filter()).exists():
                result["skipped"] += 1
                continue

            result["considered"] += 1

            config.public_next_check_at = now + RECHECK
            config.public_last_error = ""

            try:
                validate_public_authorization(config, at=now)

                if config.account.username.casefold() in legacy_accounts:
                    raise ValidationError(
                        "Account is enrolled in legacy AutoPost."
                    )

                legacy = ScheduledPublication.objects.filter(
                    creator_id=config.account_id,
                    publication_key__startswith="ai:",
                )

                if legacy.exclude(
                    status__in=["published", "failed"]
                ).exists():
                    raise ValidationError(
                        "Account has a pending legacy publication."
                    )

                balance = BidWallet.objects.filter(
                    user_id=config.account_id
                ).values_list("credits", flat=True).first()

                fee = publication_fee(config.account)

                if balance is None or balance < fee:
                    raise InsufficientPublicationCredits(
                        "Insufficient publication credits."
                    )

                schedule = now + timedelta(minutes=1)

                last_public = config.publications.filter(
                    status=AutoPostPublication.STATUS_PUBLISHED,
                    published_at__isnull=False,
                ).order_by(
                    "-published_at"
                ).values_list("published_at", flat=True).first()

                last_legacy = legacy.filter(
                    status="published",
                    published_at__isnull=False,
                ).order_by(
                    "-published_at"
                ).values_list("published_at", flat=True).first()

                last_slot = config.publications.exclude(
                    public_terminal_failure_filter()
                ).order_by(
                    "-scheduled_for"
                ).values_list("scheduled_for", flat=True).first()

                for previous in (
                    last_public, last_legacy, last_slot
                ):
                    if previous is not None:
                        schedule = max(schedule, previous + INTERVAL)

                if schedule > now + INTERVAL:
                    config.public_next_check_at = max(
                        now + RECHECK,
                        schedule - INTERVAL,
                    )
                    result["waiting"] += 1

                else:
                    reserve_autopost(
                        account_id=config.account_id,
                        request_key=(
                            f"public-sequence-{config.next_sequence}"
                        ),
                        scheduled_for=schedule,
                    )

                    result["reserved"] += 1

            except InsufficientPublicationCredits:
                config.public_last_error = "insufficient_credits"
                result["waiting"] += 1

            except ValidationError as exc:
                config.public_last_error = str(exc)[:500]
                result["waiting"] += 1

            config.save(update_fields=[
                "public_next_check_at",
                "public_last_error",
            ])

    return result


def finalize_one_public_autopost():
    """Finalize one due public job; defer failures without charging."""

    now = timezone.now()

    publication_id = (
        AutoPostPublication.objects.filter(
            billing_mode="pay_per_post",
            status=AutoPostPublication.STATUS_READY,
            configuration__billing_mode="pay_per_post",
            configuration__enabled=True,
            configuration__account__is_active=True,
            configuration__pay_per_post_authorized_at__lte=now,
            scheduled_for__lte=now,
        )
        .filter(
            Q(next_retry_at__isnull=True)
            | Q(next_retry_at__lte=now)
        )
        .order_by("scheduled_for", "pk")
        .values_list("pk", flat=True)
        .first()
    )

    if publication_id is None:
        return {"status": "none"}

    try:
        post = publish_ready_autopost(publication_id)

        return {
            "status": "published",
            "publication_id": publication_id,
            "post_id": post.pk,
        }

    except InsufficientPublicationCredits:
        reason = "insufficient_credits"

    except (ValidationError, BillingConfigurationError):
        reason = "publication_validation_or_configuration"

    except Exception:
        logger.exception("Public AutoPost finalization failed.")
        reason = "temporary_publication_failure"

    AutoPostPublication.objects.filter(
        pk=publication_id,
        status=AutoPostPublication.STATUS_READY,
    ).update(
        next_retry_at=timezone.now() + RECHECK,
        last_error=reason,
    )

    return {
        "status": "waiting",
        "publication_id": publication_id,
        "reason": reason,
    }


def recover_unavailable_public_media(*, limit=20):
    """Abandon only unusable, unbilled public reservations."""

    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Recovery limit must be between 1 and 100.")

    now = timezone.now()

    candidates = list(
        AutoPostPublication.objects.filter(
            public_pending_filter(),
            billing_mode="pay_per_post",
        )
        .filter(
            Q(media_asset__is_active=False)
            | ~Q(media_asset__account_id=F("configuration__account_id"))
            | Q(status=AutoPostPublication.STATUS_FAILED)
            | Q(
                status=AutoPostPublication.STATUS_READY,
                next_retry_at__lte=now,
            )
        )
        .order_by("updated_at", "pk")
        .values_list("pk", "configuration_id")[:limit]
    )

    abandoned = 0

    for publication_id, config_id in candidates:
        with transaction.atomic():

            config = (
                AutoPostConfiguration.objects
                .select_for_update(skip_locked=True)
                .filter(pk=config_id)
                .first()
            )

            if config is None:
                continue

            publication = (
                AutoPostPublication.objects
                .select_for_update(skip_locked=True, of=("self",))
                .select_related("media_asset")
                .filter(
                    public_pending_filter(),
                    pk=publication_id,
                    configuration_id=config_id,
                    billing_mode="pay_per_post",
                )
                .first()
            )

            if publication is None:
                continue

            if (
                publication.feed_post_id is not None
                or hasattr(publication, "publication_billing_receipt")
            ):
                continue

            asset = publication.media_asset

            unavailable = (
                not asset.is_active
                or asset.account_id != config.account_id
            )

            if not unavailable:
                try:
                    unavailable = not asset.image.storage.exists(
                        asset.image.name
                    )
                except Exception:
                    # A storage outage does not prove permanent loss.
                    logger.exception("AutoPost media availability check failed.")
                    continue

            if not unavailable:
                publication.save(update_fields=["updated_at"])
                continue

            publication.status = AutoPostPublication.STATUS_FAILED
            publication.next_retry_at = None
            publication.last_error = "media_unavailable"
            publication.claim_token = None
            publication.claimed_at = None
            publication.lease_expires_at = None

            publication.save(update_fields=[
                "status",
                "next_retry_at",
                "last_error",
                "claim_token",
                "claimed_at",
                "lease_expires_at",
                "updated_at",
            ])

            config.public_next_check_at = timezone.now()
            config.save(update_fields=["public_next_check_at"])

            abandoned += 1

    return {"abandoned": abandoned}
