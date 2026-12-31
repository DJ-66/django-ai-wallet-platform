import os
import io
import warnings
import hashlib
import json
import random
from hashlib import sha256
from random import Random
import stat
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from PIL import Image
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from auctions.ai_services.creator_copy import (
    CreatorCopyError,
    generate_creator_post_copy,
)
from auctions.ai_services.legacy_suffix_adapter import suffix_enabled
from auctions.ai_services.legacy_gemma_closer import CreativeCloserError
from auctions.ai_services.legacy_publication_reservation import (
    claim_existing_ai_preparation,
    reserve_ai_publication,
    paid_generation_current,
    paid_fresh_publication_key,
    paid_recycling_key_current,
    paid_fresh_retry_key_current,
    claim_ai_reservation,
)
from auctions.ai_services.legacy_claimed_preparation import (
    prepare_claimed_ai_publication,
    prepare_claimed_v2_ai_publication,
)
from auctions.ai_services.secure_creator_media import (
    MAX_SOURCE_BYTES,
    read_creator_media,
)
from auctions.ai_services.creator_hashtag_selection import (
    split_creator_hashtag_pool,
)
from auctions.models import ScheduledPublication


User = get_user_model()

DEFAULT_SOURCE_ROOT = Path("/creator-packs")

MANIFEST_PATH = (
    Path(settings.BASE_DIR)
    / "auctions"
    / "data"
    / "ai_creator_media_manifest.json"
)

IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
}

EXCLUDED_DIRECTORY_NAMES = {
    "explicit",
}

TITLES = [
    "Today's Mood ✨",
    "Fresh Look 📸",
    "A New Favorite 🖤",
    "Creative Energy ✨",
    "From the Collection",
    "Today's Look",
    "New Drop ✨",
    "Camera Roll Favorite 📸",
    "A Little Something New",
    "Current Mood 🖤",
    "Latest Favorite",
    "New From My World ✨",
]

CAPTIONS = [
    "A new favorite from the collection.",
    "Fresh from the camera roll. 📸",
    "Adding this one to the collection. 🖤",
    "A little something from today's creative mood.",
    "One more moment worth sharing. ✨",
    "New look, new post, same creative energy.",
    "From the latest collection. 📸",
    "A new addition to my digital world.",
    "Sharing another favorite today. ✨",
    "This one deserved a spot on the feed.",
    "A little glimpse from the latest set.",
    "Another moment from behind the scenes. 📸",
]

RELEASE_INTERVAL = timedelta(hours=24)


def publication_key(account, source_path):
    digest = hashlib.sha256(
        f"{account.lower()}:{source_path}".encode()
    ).hexdigest()[:24]

    return f"ai:{account.lower()}:{digest}"


def choose_public_media_id(
    *,
    eligible_ids,
    publication_counts,
    previous_id,
    publication_key,
):
    """Prefer least-used eligible media and avoid consecutive repeats."""

    candidates = sorted(set(eligible_ids))

    if not candidates:
        raise ValueError("No eligible AutoPost images available.")

    if len(candidates) > 1 and previous_id in candidates:
        candidates.remove(previous_id)

    least_used = min(
        publication_counts.get(media_id, 0)
        for media_id in candidates
    )

    preferred = [
        media_id for media_id in candidates
        if publication_counts.get(media_id, 0) == least_used
    ]

    seed = sha256(publication_key.encode("utf-8")).digest()

    return Random(seed).choice(preferred)


class Command(BaseCommand):
    help = (
        "Queue one next daily publication for each AI creator. "
        "Initial creator slots are staggered across 24 hours; "
        "subsequent slots extend that creator's queue by 24 hours."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--source-root",
            default=str(DEFAULT_SOURCE_ROOT),
        )
        parser.add_argument(
            "--seed",
            type=int,
            default=14,
        )
        parser.add_argument(
            "--start-delay-minutes",
            type=int,
            default=60,
            help=(
                "Delay before the first slot for creators with no "
                "publication history. Default: 60 minutes."
            ),
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
        )

    def _load_manifest(self):
        return json.loads(MANIFEST_PATH.read_text())

    def _eligible_files(
        self,
        *,
        source_root,
        creator,
        already_scheduled,
    ):
        reserved = creator.get("avatar_source")
        eligible = []

        for pack_name in creator["packs"]:
            pack = source_root / pack_name

            if not pack.is_dir() or pack.is_symlink():
                continue

            for path in pack.rglob("*"):
                if not path.is_file():
                    continue

                if path.suffix.lower() not in IMAGE_EXTENSIONS:
                    continue

                # Reject symlinks, inaccessible files, and oversized
                # sources before reserving a publication.
                try:
                    if path.is_symlink():
                        continue
                    source_info = path.stat(
                        follow_symlinks=False,
                    )
                except (OSError, ValueError):
                    continue

                if not stat.S_ISREG(source_info.st_mode):
                    continue

                if source_info.st_size > MAX_SOURCE_BYTES:
                    continue

                relative_path = path.relative_to(source_root)

                if any(
                    part.lower() in EXCLUDED_DIRECTORY_NAMES
                    for part in relative_path.parts[:-1]
                ):
                    continue

                relative = str(relative_path)

                if relative == reserved:
                    continue

                if relative in already_scheduled:
                    continue

                eligible.append(relative)

        return sorted(eligible)

    def _choose_valid_source(
        self, *, source_root, eligible, rng
    ):
        remaining = list(eligible)

        while remaining:
            relative = rng.choice(remaining)
            remaining.remove(relative)

            try:
                raw = read_creator_media(
                    source_root=source_root,
                    relative_path=relative,
                )

                with warnings.catch_warnings():
                    warnings.simplefilter(
                        "error",
                        Image.DecompressionBombWarning,
                    )

                    with Image.open(io.BytesIO(raw)) as image:
                        if image.format not in {
                            "JPEG", "PNG", "WEBP",
                        }:
                            continue

                        image.verify()

                    with Image.open(io.BytesIO(raw)) as image:
                        image.load()

                return relative

            except (
                ValidationError,
                OSError,
                ValueError,
                SyntaxError,
                EOFError,
                Image.DecompressionBombError,
                Image.DecompressionBombWarning,
            ):
                continue

        return None

    def handle(self, *args, **options):
        source_root = Path(
            options["source_root"]
        ).resolve()

        seed = options["seed"]
        start_delay_minutes = options["start_delay_minutes"]
        dry_run = options["dry_run"]

        if start_delay_minutes < 0:
            raise CommandError(
                "--start-delay-minutes cannot be negative."
            )

        manifest = self._load_manifest()
        creators = manifest["creators"]

        if not creators:
            raise CommandError(
                "AI creator manifest contains no creators."
            )

        now = timezone.now()
        initial_start = (
            now
            + timedelta(minutes=start_delay_minutes)
        )
        rng = random.Random(seed)

        # Stable initial slot spacing:
        # 24 hours / number of active publishing identities.
        slot_spacing = RELEASE_INTERVAL / len(creators)

        proposals = []

        for slot_index, creator in enumerate(creators):
            account = creator["account"]

            user = User.objects.filter(
                username__iexact=account
            ).first()

            if user is None:
                raise CommandError(
                    f"Manifest account does not exist: @{account}"
                )

            # Recover unfinished AI caption preparation before
            # selecting new media or generating vision copy.
            if suffix_enabled():
                has_preparation_draft = (
                    ScheduledPublication.objects.filter(
                        creator=user,
                        publication_key__startswith="ai:",
                        status=ScheduledPublication.STATUS_DRAFT,
                        campaign_key__in=("ai_preparing", "ai_v2_preparing"),
                    ).exists()
                )

                if has_preparation_draft:
                    from django.db.models import Exists, OuterRef, Q

                    ai_history = ScheduledPublication.objects.filter(
                        creator=user,
                        publication_key__startswith="ai:",
                    )

                    newer_published = ai_history.filter(
                        status=ScheduledPublication.STATUS_PUBLISHED,
                    ).filter(
                        Q(created_at__gt=OuterRef("created_at"))
                        | Q(
                            created_at=OuterRef("created_at"),
                            pk__gt=OuterRef("pk"),
                        )
                    )

                    recoverable_draft_exists = ai_history.filter(
                        status=ScheduledPublication.STATUS_DRAFT,
                        campaign_key__in=("ai_preparing", "ai_v2_preparing"),
                        media_asset__isnull=True,
                    ).annotate(
                        superseded=Exists(newer_published),
                    ).filter(
                        superseded=False,
                    ).exists()

                    if not recoverable_draft_exists:
                        has_preparation_draft = False

                if has_preparation_draft:
                    if dry_run:
                        self.stdout.write(
                            f"@{account} preparation recovery pending"
                        )
                        continue

                    claim = claim_existing_ai_preparation(
                        creator=user,
                    )

                    if claim is None:
                        continue

                    reservation_id, token = claim

                    try:
                        preparation_marker = (
                            ScheduledPublication.objects
                            .values_list("campaign_key", flat=True)
                            .get(pk=reservation_id)
                        )
                        prepare_recovered = (
                            prepare_claimed_v2_ai_publication
                            if preparation_marker == "ai_v2_preparing"
                            else prepare_claimed_ai_publication
                        )
                        recovered = prepare_recovered(
                            reservation_id=reservation_id,
                            token=token,
                            bio=creator.get("bio", ""),
                        )
                    except CreativeCloserError as exc:
                        self.stderr.write(
                            f"@{account} recovery deferred: {exc}"
                        )
                        continue

                    if recovered:
                        self.stdout.write(
                            f"@{account} preparation recovered "
                            f"publication={reservation_id}"
                        )

                    continue

            has_pending = (
                ScheduledPublication.objects
                .filter(
                    creator=user,
                    status__in=[
                        ScheduledPublication.STATUS_QUEUED,
                        ScheduledPublication.STATUS_PUBLISHING,
                    ],
                )
                .exists()
            )

            if has_pending:
                continue

            history = (
                ScheduledPublication.objects
                .filter(creator=user)
                .exclude(
                    status=ScheduledPublication.STATUS_FAILED
                )
                .order_by("-scheduled_for")
            )

            latest = history.first()

            from auctions.ai_services.autopost_publication_billing import (
                billing_enabled,
                approved_pilot_ids,
            )

            paid = (
                billing_enabled()
                and user.pk in approved_pilot_ids()
            )

            paid_anchor_id = None
            selected_key = None
            published = []

            if paid:
                published = list(
                    ScheduledPublication.objects.filter(
                        creator=user,
                        status=ScheduledPublication.STATUS_PUBLISHED,
                        publication_key__startswith="ai:",
                        media_asset__isnull=True,
                        published_at__isnull=False,
                    ).order_by("-published_at", "-pk")
                )

                paid_anchor_id = (
                    published[0].pk if published else 0
                )

                already_scheduled = set(
                    ScheduledPublication.objects.filter(
                        creator=user
                    ).values_list("source_path", flat=True)
                )
            else:
                already_scheduled = set(
                    history.values_list(
                        "source_path", flat=True
                    )
                )

            eligible = self._eligible_files(
                source_root=source_root,
                creator=creator,
                already_scheduled=already_scheduled,
            )

            # Always try fresh and valid media first.
            source_path = self._choose_valid_source(
                source_root=source_root,
                eligible=eligible,
                rng=rng,
            )

            if source_path is None and paid and published:

                key = paid_recycling_key_current(
                    creator_id=user.pk,
                    anchor_id=paid_anchor_id,
                )

                if key is not None and not (
                    ScheduledPublication.objects.filter(
                        publication_key=key
                    ).exists()
                ):

                    counts = {}

                    for previous in published:
                        path = previous.source_path
                        counts[path] = counts.get(path, 0) + 1

                    available = set(
                        self._eligible_files(
                            source_root=source_root,
                            creator=creator,
                            already_scheduled=set(),
                        )
                    ) & set(counts)

                    while available:
                        chosen = choose_public_media_id(
                            eligible_ids=available,
                            publication_counts=counts,
                            previous_id=published[0].source_path,
                            publication_key=key,
                        )

                        available.remove(chosen)

                        source_path = self._choose_valid_source(
                            source_root=source_root,
                            eligible=[chosen],
                            rng=rng,
                        )

                        if source_path is not None:
                            selected_key = key
                            break

            if source_path is None and paid:

                failed_paths = set(
                    ScheduledPublication.objects.filter(
                        creator=user,
                        status=ScheduledPublication.STATUS_FAILED,
                        publication_key__startswith="ai:",
                        media_asset__isnull=True,
                    ).values_list("source_path", flat=True)
                )

                failed_paths &= set(
                    self._eligible_files(
                        source_root=source_root,
                        creator=creator,
                        already_scheduled=set(),
                    )
                )

                while failed_paths:
                    chosen = rng.choice(sorted(failed_paths))
                    failed_paths.remove(chosen)

                    retry_key = paid_fresh_retry_key_current(
                        creator_id=user.pk,
                        source_path=chosen,
                    )

                    if retry_key is None:
                        continue

                    source_path = self._choose_valid_source(
                        source_root=source_root,
                        eligible=[chosen],
                        rng=rng,
                    )

                    if source_path is not None:
                        selected_key = retry_key
                        break

            if source_path is None:
                self.stderr.write(
                    f"@{account} has no eligible decodable images; "
                    "skipping creator."
                )
                continue

            if selected_key is None:
                if paid:
                    selected_key = paid_fresh_publication_key(
                        creator_id=user.pk,
                        source_path=source_path,
                    )
                else:
                    selected_key = publication_key(account, source_path)

            if latest is None:
                scheduled_for = (
                    initial_start + slot_spacing * slot_index
                )
            else:
                scheduled_for = max(
                    now,
                    latest.scheduled_for + RELEASE_INTERVAL,
                )

            if paid and published:
                scheduled_for = max(
                    scheduled_for,
                    published[0].published_at + RELEASE_INTERVAL,
                )

            hashtag_pool = creator.get(
                "post_style",
                {},
            ).get(
                "hashtags",
                [],
            )

            if len(hashtag_pool) < 5:
                raise CommandError(
                    f"@{account} requires at least 5 "
                    "post_style hashtags."
                )

            try:
                identity_tag, vision_pool = split_creator_hashtag_pool(
                    hashtag_pool,
                    rng=rng,
                )
            except ValueError as exc:
                raise CommandError(
                    f"@{account}: {exc}"
                ) from exc

            title = None
            caption = None
            selected_hashtags = None
            copy_source = "template"

            # Vision copy is attempted only after the pending-row
            # guard and safe-media selection have succeeded.
            if settings.CREATOR_VISION_COPY_ENABLED:
                try:
                    generated = generate_creator_post_copy(
                        image_path=source_root / source_path,
                        account=account,
                        bio=creator.get("bio", ""),
                        approved_hashtags=vision_pool,
                    )

                    title = generated["title"]
                    caption = generated["caption"]
                    selected_hashtags = (
                        generated["hashtags"]
                        + [identity_tag]
                    )
                    copy_source = "vision"

                except CreatorCopyError as exc:
                    self.stderr.write(
                        f"@{account} vision copy deferred: {exc}"
                    )
                    continue

            if selected_hashtags is None:
                selected_hashtags = rng.sample(
                    [identity_tag] + vision_pool,
                    5,
                )
                title = rng.choice(TITLES)
                caption = rng.choice(CAPTIONS)

            from auctions.hashtag_intelligence import (
                with_creator_hashtag,
            )

            selected_hashtags = with_creator_hashtag(
                selected_hashtags, user
            )

            hashtags = selected_hashtags + ["FANZ"]

            content = (
                caption
                + "\n\n"
                + " ".join(
                    f"#{tag}"
                    for tag in hashtags
                )
            )

            proposals.append(
                {
                    "creator": user,
                    "account": account,
                    "source_path": source_path,
                    "scheduled_for": scheduled_for,
                    "selected_key": selected_key,
                    "paid_anchor_id": paid_anchor_id,
                    "title": title,
                    "content": content,
                    "copy_source": copy_source,
                    "bio": creator.get("bio", ""),
                }
            )

        self.stdout.write(
            "\n=== AI DAILY PUBLICATION PLAN ==="
        )
        self.stdout.write(
            f"identities={len(creators)} "
            f"interval_hours={RELEASE_INTERVAL.total_seconds() / 3600:g} "
            f"seed={seed}"
        )

        created = 0

        for proposal in proposals:
            account = proposal["account"]
            source_path = proposal["source_path"]
            scheduled_for = proposal["scheduled_for"]

            key = proposal["selected_key"]

            self.stdout.write(
                f"{scheduled_for.isoformat()} "
                f"| @{account:<20} "
                f"| copy={proposal['copy_source']:<8} "
                f"| {source_path}"
            )

            if dry_run:
                continue

            if suffix_enabled():
                use_v2 = (
                    os.environ.get("FANZ_AUTOPOSTER_V2_ENABLED", "0")
                    == "1"
                )
                paid_kwargs = {}

                if proposal["paid_anchor_id"] is not None:
                    paid_kwargs["expected_paid_anchor_id"] = (
                        proposal["paid_anchor_id"]
                    )

                reservation = reserve_ai_publication(
                    preparation_marker=(
                        "ai_v2_preparing" if use_v2 else "ai_preparing"
                    ),
                    creator=proposal["creator"],
                    publication_key=key,
                    source_path=source_path,
                    scheduled_for=scheduled_for,
                    title=proposal["title"],
                    content=proposal["content"],
                    **paid_kwargs,
                )

                if reservation is None:
                    continue

                claim = claim_ai_reservation(
                    reservation_id=reservation.pk,
                )

                if claim is None:
                    raise CommandError(
                        "New AI reservation could not be claimed"
                    )

                reservation_id, token = claim

                try:
                    prepare_selected = (
                        prepare_claimed_v2_ai_publication
                        if use_v2
                        else prepare_claimed_ai_publication
                    )
                    finalized = prepare_selected(
                        reservation_id=reservation_id,
                        token=token,
                        bio=proposal.get("bio", ""),
                    )
                except CreativeCloserError as exc:
                    self.stderr.write(
                        f"@{account} Gemma preparation deferred: {exc}"
                    )
                    continue

                if finalized:
                    created += 1

                continue

            with transaction.atomic():
                if proposal["paid_anchor_id"] is not None:
                    locked_creator = (
                        User.objects.select_for_update().get(
                            pk=proposal["creator"].pk
                        )
                    )

                    if not paid_generation_current(
                        creator=locked_creator,
                        expected_anchor_id=proposal["paid_anchor_id"],
                        publication_key=key,
                        source_path=source_path,
                        scheduled_for=scheduled_for,
                    ):
                        continue

                _, was_created = (
                    ScheduledPublication.objects.get_or_create(
                        publication_key=key,
                        defaults={
                            "creator": proposal["creator"],
                            "source_path": source_path,
                            "title": proposal["title"],
                            "content": proposal["content"],
                            "scheduled_for": scheduled_for,
                            "status": (
                                ScheduledPublication.STATUS_QUEUED
                            ),
                        },
                    )
                )

            if was_created:
                created += 1

        if dry_run:
            self.stdout.write(
                "\nai_publication_action=dry_run"
            )
            self.stdout.write(
                f"ai_publication_would_create={len(proposals)}"
            )
        else:
            self.stdout.write(
                f"\nai_publication_created={created}"
            )
            self.stdout.write(
                f"ai_publication_requested={len(proposals)}"
            )
