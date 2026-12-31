from auctions.ai_services.creator_publishing_attempts import (
    create_attempt_for_locked_publication,
    validate_locked_publishing_attempt,
)
from auctions.models import CreatorPublishingAttempt
import os
import json
import mimetypes
from datetime import timedelta

from django.db.models import Exists, OuterRef, Q
from django.contrib.auth import get_user_model

from auctions.ai_services.autopost_publication_billing import (
    billing_enabled,
    approved_pilot_ids,
    is_billable_publication,
    record_publication_fee,
    InsufficientPublicationCredits,
)
from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from auctions.feed_publishing import publish_feed_post
from auctions.promotional_publishing import (
    publish_promotional_publication,
)
from auctions.ai_services.legacy_suffix_adapter import (
    suffix_context_for_publication,
)
from auctions.ai_services.legacy_suffix_assembly import (
    decorate_creator_caption,
)
from auctions.ai_services.legacy_prepared_validation import (
    MARKERS,
    validate_prepared_publication,
)
from auctions.models import ScheduledPublication


DEFAULT_SOURCE_ROOT = Path("/creator-packs")
MANIFEST_PATH = (
    Path(settings.BASE_DIR)
    / "auctions"
    / "data"
    / "ai_creator_media_manifest.json"
)


class PublicationCadenceDeferred(RuntimeError):
    def __init__(self, next_release):
        self.next_release = next_release
        super().__init__("AutoPost 24-hour cadence pending.")


class Command(BaseCommand):
    help = "Publish the next due queued FANZ publication."

    def add_arguments(self, parser):
        parser.add_argument(
            "--source-root",
            default=str(DEFAULT_SOURCE_ROOT),
        )
        parser.add_argument(
            "--publication-id",
            type=int,
            default=None,
            help=(
                "Publish one specific queued publication immediately, "
                "regardless of scheduled_for."
            ),
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
        )

    def _reserved_avatar_paths(self):
        data = json.loads(MANIFEST_PATH.read_text())

        return {
            creator["avatar_source"]
            for creator in data["creators"]
            if creator.get("avatar_source")
        }

    def _resolve_source(self, source_root, relative_path):
        root = source_root.resolve()
        source = (root / relative_path).resolve()

        try:
            source.relative_to(root)
        except ValueError as exc:
            raise CommandError(
                "Scheduled source path escapes creator source root."
            ) from exc

        return source

    def _recover_expired_pilot_attempts(self):
        if not billing_enabled():
            return 0

        now = timezone.now()
        recovered = 0

        expired_attempts = (
            CreatorPublishingAttempt.objects.filter(
                publication_id=OuterRef("pk"),
                status=CreatorPublishingAttempt.STATUS_ACTIVE,
                lease_expires_at__lte=now,
            )
        )

        with transaction.atomic():
            publications = list(
                ScheduledPublication.objects
                .select_for_update(skip_locked=True)
                .filter(
                    creator_id__in=approved_pilot_ids(),
                    publication_key__startswith="ai:",
                    media_asset__isnull=True,
                    feed_post__isnull=True,
                    status=ScheduledPublication.STATUS_PUBLISHING,
                )
                .annotate(
                    expired_attempt=Exists(expired_attempts)
                )
                .filter(expired_attempt=True)
                .order_by("pk")[:46]
            )

            for publication in publications:
                attempt = (
                    CreatorPublishingAttempt.objects
                    .select_for_update()
                    .filter(
                        publication=publication,
                        status=CreatorPublishingAttempt.STATUS_ACTIVE,
                    )
                    .first()
                )

                if attempt is None:
                    continue

                if attempt.lease_expires_at > timezone.now():
                    continue

                attempt.status = (
                    CreatorPublishingAttempt.STATUS_ABANDONED
                )
                attempt.last_error = (
                    "Expired publishing ownership recovered."
                )
                attempt.save(
                    update_fields=[
                        "status",
                        "last_error",
                        "updated_at",
                    ]
                )

                publication.status = (
                    ScheduledPublication.STATUS_QUEUED
                )
                publication.billing_retry_at = None
                publication.last_error = attempt.last_error

                publication.save(
                    update_fields=[
                        "status",
                        "billing_retry_at",
                        "last_error",
                        "updated_at",
                    ]
                )

                recovered += 1

        return recovered

    def _claim_next(self, publication_id=None, dry_run=False):
        if not dry_run and billing_enabled():
            recovered = self._recover_expired_pilot_attempts()

            if recovered:
                self.stdout.write(
                    f"scheduled_publication_recovered={recovered}"
                )

        now = timezone.now()

        with transaction.atomic():
            queryset = (
                ScheduledPublication.objects
                .select_for_update(skip_locked=True)
                .filter(
                    status=ScheduledPublication.STATUS_QUEUED,
                )
            )

            if billing_enabled() and not dry_run:
                pilot_ids = approved_pilot_ids()

                pilot_ai = Q(
                    creator_id__in=pilot_ids,
                    publication_key__startswith="ai:",
                    media_asset__isnull=True,
                )

                earlier_pending_ai = (
                    ScheduledPublication.objects.filter(
                        creator_id=OuterRef("creator_id"),
                        pk__lt=OuterRef("pk"),
                        publication_key__startswith="ai:",
                        media_asset__isnull=True,
                        status__in=[
                            ScheduledPublication.STATUS_QUEUED,
                            ScheduledPublication.STATUS_PUBLISHING,
                        ],
                    )
                )

                queryset = queryset.annotate(
                    earlier_ai_pending=Exists(earlier_pending_ai)
                ).filter(
                    ~pilot_ai
                    | Q(
                        earlier_ai_pending=False,
                    )
                ).filter(
                    ~pilot_ai
                    | Q(billing_retry_at__isnull=True)
                    | Q(billing_retry_at__lte=now)
                )

            if publication_id is not None:
                queryset = queryset.filter(
                    pk=publication_id,
                )
            else:
                queryset = queryset.filter(
                    scheduled_for__lte=now,
                )

                promo_enabled = (
                    os.environ.get(
                        "FANZ_PROMOTIONAL_PUBLISHING_ENABLED",
                        "false",
                    ).strip().lower()
                    in ("1", "true", "yes", "on")
                )

                if not promo_enabled:
                    queryset = queryset.filter(
                        media_asset__isnull=True,
                    )

            publication = (
                queryset
                .order_by(
                    "scheduled_for",
                    "id",
                )
                .first()
            )

            if publication is None:
                return None

            publication.status = (
                ScheduledPublication.STATUS_PUBLISHING
            )
            publication.attempt_count += 1
            publication.last_error = ""
            publication.save(
                update_fields=[
                    "status",
                    "attempt_count",
                    "last_error",
                    "updated_at",
                ]
            )

            # Promotional publishing and dry-runs retain their
            # existing behavior without creator attempt ownership.
            if dry_run or publication.media_asset_id is not None:
                return publication.pk, None, None

            attempt = create_attempt_for_locked_publication(
                publication,
            )

            if attempt is None:
                raise RuntimeError(
                    "Unable to create creator publishing attempt."
                )

            attempt_id, token = attempt
            return publication.pk, attempt_id, token

    def _mark_failed(self, publication_id, message):
        ScheduledPublication.objects.filter(
            pk=publication_id,
            status=ScheduledPublication.STATUS_PUBLISHING,
        ).update(
            status=ScheduledPublication.STATUS_FAILED,
            last_error=str(message)[:4000],
            updated_at=timezone.now(),
        )

    def _defer_creator_billing(
        self,
        publication_id,
        attempt_id,
        token,
        next_release=None,
    ):
        with transaction.atomic():
            publication = (
                ScheduledPublication.objects
                .select_for_update()
                .get(pk=publication_id)
            )

            attempt = validate_locked_publishing_attempt(
                publication, attempt_id, token,
            )

            publication.status = (
                ScheduledPublication.STATUS_QUEUED
            )
            publication.billing_retry_at = (
                timezone.now() + timedelta(seconds=60)
            )
            publication.last_error = (
                "Insufficient credits for AutoPost publication."
            )

            if next_release is not None:
                publication.scheduled_for = max(
                    publication.scheduled_for,
                    next_release,
                )
                publication.billing_retry_at = None
                publication.last_error = (
                    "AutoPost 24-hour cadence pending."
                )
            publication.save(
                update_fields=[
                    "status",
                    "billing_retry_at",
                    "scheduled_for",
                    "last_error",
                    "updated_at",
                ]
            )

            attempt.status = (
                CreatorPublishingAttempt.STATUS_ABANDONED
            )
            attempt.last_error = publication.last_error
            attempt.save(
                update_fields=[
                    "status",
                    "last_error",
                    "updated_at",
                ]
            )

    def _mark_creator_failed(
        self,
        publication_id,
        attempt_id,
        token,
        message,
    ):
        """
        Fail only the currently owned creator attempt.

        An expired or superseded attempt cannot modify
        the publication or another worker's attempt.
        """
        with transaction.atomic():
            publication = (
                ScheduledPublication.objects
                .select_for_update()
                .get(pk=publication_id)
            )

            attempt = (
                CreatorPublishingAttempt.objects
                .select_for_update()
                .filter(
                    pk=attempt_id,
                    publication_id=publication_id,
                )
                .first()
            )

            if (
                attempt is None
                or attempt.token != token
                or attempt.status
                != CreatorPublishingAttempt.STATUS_ACTIVE
                or attempt.lease_expires_at <= timezone.now()
                or publication.status
                != ScheduledPublication.STATUS_PUBLISHING
                or publication.media_asset_id is not None
                or publication.feed_post_id is not None
            ):
                return False

            publication.status = ScheduledPublication.STATUS_FAILED
            publication.last_error = str(message)[:4000]
            publication.save(
                update_fields=[
                    "status",
                    "last_error",
                    "updated_at",
                ]
            )

            attempt.status = CreatorPublishingAttempt.STATUS_FAILED
            attempt.last_error = str(message)[:4000]
            attempt.save(
                update_fields=[
                    "status",
                    "last_error",
                    "updated_at",
                ]
            )

            return True

    def handle(self, *args, **options):
        source_root = Path(options["source_root"])
        dry_run = options["dry_run"]
        requested_publication_id = options["publication_id"]

        claim = self._claim_next(
            publication_id=requested_publication_id,
            dry_run=dry_run,
        )

        if claim is None:
            self.stdout.write("scheduled_publication_due=none")
            return

        publication_id, attempt_id, token = claim

        publication = (
            ScheduledPublication.objects
            .select_related("creator")
            .get(pk=publication_id)
        )

        # Reusable platform media follows its own publishing
        # path. The original library image is never consumed.
        if publication.media_asset_id is not None:
            promo_enabled = (
                os.environ.get(
                    "FANZ_PROMOTIONAL_PUBLISHING_ENABLED",
                    "false",
                ).strip().lower()
                in ("1", "true", "yes", "on")
            )

            if not promo_enabled:
                ScheduledPublication.objects.filter(
                    pk=publication.id,
                    status=ScheduledPublication.STATUS_PUBLISHING,
                ).update(
                    status=ScheduledPublication.STATUS_QUEUED,
                    attempt_count=max(
                        publication.attempt_count - 1,
                        0,
                    ),
                    updated_at=timezone.now(),
                )

                self.stdout.write(
                    "scheduled_publication_promo=disabled"
                )
                return

            if dry_run:
                ScheduledPublication.objects.filter(
                    pk=publication.id,
                    status=ScheduledPublication.STATUS_PUBLISHING,
                ).update(
                    status=ScheduledPublication.STATUS_QUEUED,
                    attempt_count=max(
                        publication.attempt_count - 1,
                        0,
                    ),
                    updated_at=timezone.now(),
                )

                self.stdout.write(
                    "scheduled_publication_action=would_publish_promo"
                )
                return

            try:
                post = publish_promotional_publication(
                    publication.id
                )
            except Exception as exc:
                self._mark_failed(
                    publication.id,
                    f"{type(exc).__name__}: {exc}",
                )
                raise

            self.stdout.write(
                self.style.SUCCESS(
                    f"scheduled_publication_post={post.pk}"
                )
            )
            self.stdout.write(
                "scheduled_publication_source_consumed=false"
            )
            return

        # Legacy AI publications require a working-copy path.
        # Promotional publications were handled above.
        if not publication.source_path.strip():
            message = (
                "Scheduled publication has no source image."
            )

            if dry_run:
                ScheduledPublication.objects.filter(
                    pk=publication.id,
                    status=ScheduledPublication.STATUS_PUBLISHING,
                ).update(
                    status=ScheduledPublication.STATUS_QUEUED,
                    attempt_count=max(
                        publication.attempt_count - 1,
                        0,
                    ),
                    updated_at=timezone.now(),
                )
            else:
                self._mark_creator_failed(
                    publication.id, attempt_id, token,
                    message,
                )

            raise CommandError(message)

        source = self._resolve_source(
            source_root,
            publication.source_path,
        )

        self.stdout.write(
            f"scheduled_publication_id={publication.id}"
        )
        self.stdout.write(
            f"scheduled_publication_key="
            f"{publication.publication_key}"
        )
        self.stdout.write(
            f"scheduled_publication_creator="
            f"@{publication.creator.username}"
        )
        self.stdout.write(
            f"scheduled_publication_source={source}"
        )

        if dry_run:
            ScheduledPublication.objects.filter(
                pk=publication.id,
                status=ScheduledPublication.STATUS_PUBLISHING,
            ).update(
                status=ScheduledPublication.STATUS_QUEUED,
                attempt_count=max(
                    publication.attempt_count - 1,
                    0,
                ),
                updated_at=timezone.now(),
            )

            self.stdout.write(
                "scheduled_publication_action=would_publish"
            )
            return

        reserved = self._reserved_avatar_paths()

        if publication.source_path in reserved:
            message = (
                "Scheduled source is reserved as a creator avatar."
            )
            self._mark_creator_failed(
                publication.id, attempt_id, token, message
            )
            raise CommandError(message)

        if not source.is_file():
            message = f"Scheduled source file does not exist: {source}"
            self._mark_creator_failed(
                publication.id, attempt_id, token, message
            )
            raise CommandError(message)

        try:
            image_content_types = {
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".png": "image/png",
                ".webp": "image/webp",
                ".avif": "image/avif",
            }

            content_type = (
                image_content_types.get(source.suffix.lower())
                or mimetypes.guess_type(source.name)[0]
                or "application/octet-stream"
            )

            with source.open("rb") as fh:
                upload = SimpleUploadedFile(
                    source.name,
                    fh.read(),
                    content_type=content_type,
                )

            saved_files = []
            retain_paid_source = False

            def track_file(storage, name):
                saved_files.append((storage, name))

            try:
                with transaction.atomic():
                    locked = (
                        ScheduledPublication.objects
                        .select_for_update()
                        .get(pk=publication.id)
                    )

                    if (
                        locked.status
                        != ScheduledPublication.STATUS_PUBLISHING
                        or locked.feed_post_id is not None
                    ):
                        raise RuntimeError(
                            "Publication state changed during publish."
                        )

                    if attempt_id is not None:
                        owned_attempt = validate_locked_publishing_attempt(
                            locked, attempt_id, token,
                        )
                    else:
                        raise RuntimeError(
                            'Creator publication has no ownership attempt.'
                        )

                    # Serialize pilot AI releases per creator.
                    # Manual and promotional posts are excluded.
                    if is_billable_publication(locked):
                        get_user_model().objects.select_for_update().get(
                            pk=locked.creator_id
                        )

                        last_success = (
                            ScheduledPublication.objects
                            .filter(
                                creator_id=locked.creator_id,
                                status=ScheduledPublication.STATUS_PUBLISHED,
                                publication_key__startswith="ai:",
                                media_asset__isnull=True,
                                published_at__isnull=False,
                            )
                            .exclude(pk=locked.pk)
                            .order_by("-published_at")
                            .values_list("published_at", flat=True)
                            .first()
                        )

                        if last_success is not None:
                            next_release = (
                                last_success + timedelta(hours=24)
                            )

                            if next_release > timezone.now():
                                raise PublicationCadenceDeferred(
                                    next_release
                                )

                    if (
                        locked.publication_key.startswith(
                            ("ai:paid:v1:", "ai:recycle:v1:", "ai:retry:v1:")
                        )
                        and not is_billable_publication(locked)
                    ):
                        raise RuntimeError(
                            "Recycled publication billing authorization unavailable."
                        )

                    content = locked.content

                    is_ai = (
                        locked.publication_key.startswith("ai:")
                        and locked.media_asset_id is None
                    )

                    if (
                        is_ai
                        and locked.campaign_key.startswith("ai_")
                        and locked.campaign_key not in MARKERS
                        and locked.campaign_key != "ai_legacy_suffix"
                    ):
                        raise ValueError(
                            "Unknown AI publication preparation marker"
                        )

                    if is_ai and locked.campaign_key in MARKERS:
                        context = suffix_context_for_publication(
                            locked
                        )

                        if context is None:
                            raise ValueError(
                                "Prepared AI publication has no suffix context"
                            )

                        validate_prepared_publication(
                            username=locked.creator.username,
                            publication_key=locked.publication_key,
                            sequence=context["sequence"],
                            marker=locked.campaign_key,
                            content=content,
                        )

                    elif (
                        is_ai
                        and locked.campaign_key == "ai_legacy_suffix"
                    ):
                        context = suffix_context_for_publication(
                            locked
                        )

                        if context is not None:
                            content = decorate_creator_caption(
                                content=content,
                                language="en",
                                suffix=context["suffix"],
                                destination=context["destination"],
                            )

                    post = publish_feed_post(
                        user=publication.creator,
                        title=publication.title,
                        content=content,
                        uploads=[upload],
                        is_public=True,
                        is_paid=False,
                        unlock_price=0,
                        on_media_saved=track_file,
                    )

                    media = post.media.filter(
                        is_active=True,
                    ).first()

                    if media is None:
                        raise RuntimeError(
                            "Published post has no active media."
                        )

                    if not media.file.storage.exists(media.file.name):
                        raise RuntimeError(
                            "Published media is missing from storage."
                        )

                    locked.feed_post = post
                    locked.status = (
                        ScheduledPublication.STATUS_PUBLISHED
                    )
                    locked.published_at = timezone.now()
                    locked.last_error = ""
                    locked.save(
                        update_fields=[
                            "feed_post",
                            "status",
                            "published_at",
                            "last_error",
                            "updated_at",
                        ]
                    )

                    if is_billable_publication(locked):
                        receipt = record_publication_fee(locked)
                        retain_paid_source = receipt is not None

                        locked.billing_retry_at = None
                        locked.save(
                            update_fields=[
                                "billing_retry_at",
                                "updated_at",
                            ]
                        )

                    if (
                        locked.publication_key.startswith(
                            ("ai:paid:v1:", "ai:recycle:v1:", "ai:retry:v1:")
                        )
                        and not retain_paid_source
                    ):
                        raise RuntimeError(
                            "Recycled publication requires a billing receipt."
                        )

                    # Recheck lease before completing ownership.
                    if (
                        owned_attempt.lease_expires_at
                        <= timezone.now()
                    ):
                        raise RuntimeError(
                            "Creator publishing ownership expired."
                        )
                    owned_attempt.status = (
                        CreatorPublishingAttempt.STATUS_COMPLETED
                    )
                    owned_attempt.completed_at = timezone.now()
                    owned_attempt.save(
                        update_fields=[
                            "status",
                            "completed_at",
                            "updated_at",
                        ]
                    )

            except Exception:
                for storage, name in reversed(saved_files):
                    try:
                        storage.delete(name)
                    except Exception:
                        pass
                raise

            # Successfully billed AutoPost media stays available
            # for subsequent independently billed publications.
            # Preserve the original consumption policy otherwise.
            if not retain_paid_source:
                source.unlink()

            self.stdout.write(
                self.style.SUCCESS(
                    f"scheduled_publication_post={post.pk}"
                )
            )
            self.stdout.write(
                "scheduled_publication_source_consumed="
                + ("false" if retain_paid_source else "true")
            )

        except PublicationCadenceDeferred as exc:
            self._defer_creator_billing(
                publication.id,
                attempt_id,
                token,
                next_release=exc.next_release,
            )

            self.stdout.write(
                "scheduled_publication_cadence=deferred"
            )
            return

        except InsufficientPublicationCredits:
            self._defer_creator_billing(
                publication.id,
                attempt_id,
                token,
            )

            self.stdout.write(
                "scheduled_publication_billing=deferred"
            )
            return

        except Exception as exc:
            current = ScheduledPublication.objects.get(
                pk=publication.id
            )

            # Do not overwrite a successfully committed publication
            # merely because source cleanup failed afterward.
            if (
                current.status
                != ScheduledPublication.STATUS_PUBLISHED
            ):
                self._mark_creator_failed(
                    publication.id, attempt_id, token,
                    f"{type(exc).__name__}: {exc}",
                )

            raise
