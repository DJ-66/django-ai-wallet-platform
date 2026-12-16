from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from auctions.models import (
    UserProfile,
    UserProfileLocalizationState,
)
from auctions.profile_localization import (
    LANGUAGES,
    PROFILE_FIELDS,
    needs_translation,
    profile_field_uses_preset,
    profile_source_fingerprint,
    localize_public_profile,
)


PROFILE_LOCALIZATION_LOCK_ID = 1700142


class Command(BaseCommand):
    help = "Generate or refresh public FANZ profile translations."

    def add_arguments(self, parser):
        parser.add_argument("--username")
        parser.add_argument("--limit", type=int, default=25)
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--status", action="store_true")

    @staticmethod
    def pending_fields(profile):
        existing = {
            row.language: row
            for row in profile.translations.all()
        }

        return sum(
            needs_translation(
                existing.get(language),
                field,
                getattr(profile, field) or "",
            )
            for language in LANGUAGES
            for field in PROFILE_FIELDS
            if not profile_field_uses_preset(profile, field)
        )

    @staticmethod
    def in_cooldown(profile, now):
        state = getattr(profile, "localization_state", None)

        if not state or not state.next_retry_at:
            return False

        if (
            state.source_fingerprint
            and state.source_fingerprint
            != profile_source_fingerprint(profile)
        ):
            return False

        return state.next_retry_at > now

    @staticmethod
    def record_attempt(profile, error=None):
        with transaction.atomic():
            state, _ = (
                UserProfileLocalizationState.objects
                .select_for_update()
                .get_or_create(profile=profile)
            )

            fingerprint = profile_source_fingerprint(profile)

            if state.source_fingerprint != fingerprint:
                if state.source_fingerprint:
                    state.attempt_count = 0

            state.source_fingerprint = fingerprint
            state.last_attempt_at = timezone.now()

            if error is None:
                state.attempt_count = 0
                state.last_error = ""
                state.next_retry_at = None
            else:
                state.attempt_count += 1
                state.last_error = type(error).__name__[:255]

                delay = min(
                    30 * 2 ** min(state.attempt_count - 1, 10),
                    1440,
                )

                state.next_retry_at = (
                    state.last_attempt_at
                    + timedelta(minutes=delay)
                )

            state.save()

    def handle(self, *args, **options):
        if options["status"] or options["dry_run"]:
            return self.run_batch(*args, **options)

        if connection.vendor != "postgresql":
            raise CommandError(
                "Profile localization requires PostgreSQL "
                "worker coordination."
            )

        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_try_advisory_lock(%s)",
                [PROFILE_LOCALIZATION_LOCK_ID],
            )
            acquired = cursor.fetchone()[0]

        if not acquired:
            self.stdout.write(
                "PROFILE_LOCALIZATION_SKIPPED=LOCK_HELD"
            )
            return

        try:
            from businesses.content_localization import run_worker_batch
            try:
                result = self.run_batch(*args, **options)
            except CommandError:
                run_worker_batch(self, options)
                raise
            run_worker_batch(self, options)
            return result
        finally:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_unlock(%s)",
                    [PROFILE_LOCALIZATION_LOCK_ID],
                )

                if not cursor.fetchone()[0]:
                    raise CommandError(
                        "Profile localization lock ownership lost."
                    )

    def run_batch(self, *args, **options):
        limit = options["limit"]
        dry_run = options["dry_run"]
        username = options["username"]
        status = options["status"]

        if limit < 1:
            raise CommandError("Limit must be positive.")

        now = timezone.now()

        profiles = (
            UserProfile.objects
            .filter(user__is_active=True)
            .select_related("user", "localization_state")
            .prefetch_related("translations")
        )

        if username:
            profiles = profiles.filter(
                user__username__iexact=username
            )

            if not profiles.exists():
                raise CommandError("Profile not found.")

        if status:
            total = complete = pending = cooldown = 0

            for profile in profiles.iterator(chunk_size=100):
                total += 1

                if not self.pending_fields(profile):
                    complete += 1
                    continue

                pending += 1
                state = getattr(
                    profile, "localization_state", None
                )

                if self.in_cooldown(profile, now):
                    cooldown += 1

            self.stdout.write(f"TOTAL_PROFILES={total}")
            self.stdout.write(f"COMPLETE_PROFILES={complete}")
            self.stdout.write(f"PENDING_PROFILES={pending}")
            self.stdout.write(f"RETRY_COOLDOWN={cooldown}")
            self.stdout.write(f"ELIGIBLE_PROFILES={pending-cooldown}")
            self.stdout.write("MODE=STATUS_ONLY")
            return

        eligible = profiles

        fresh = eligible.filter(
            Q(localization_state__isnull=True)
            | Q(localization_state__attempt_count=0)
        )

        retries = eligible.filter(
            localization_state__attempt_count__gt=0
        )

        selected = []
        selected_ids = set()

        def collect(queryset, target):
            for profile in queryset.iterator(chunk_size=100):
                if len(selected) >= target:
                    break

                if profile.pk in selected_ids:
                    continue

                if self.in_cooldown(profile, now):
                    continue

                pending = self.pending_fields(profile)

                if not pending:
                    continue

                selected.append((profile, pending))
                selected_ids.add(profile.pk)

        retry_slots = 1 if limit > 1 else 0
        fresh_capacity = limit - retry_slots

        collect(
            fresh.order_by("pk"),
            fresh_capacity,
        )

        collect(
            retries.order_by(
                "localization_state__last_attempt_at", "pk"
            ),
            limit,
        )

        collect(fresh.order_by("pk"), limit)

        processed = failures = 0

        for profile, pending in selected:
            processed += 1

            if dry_run:
                self.stdout.write(
                    f"@{profile.user.username}: "
                    f"{pending} fields pending"
                )
                continue

            try:
                updated = localize_public_profile(profile)

            except Exception as exc:
                failures += 1
                self.record_attempt(profile, error=exc)

                self.stderr.write(
                    f"@{profile.user.username}: "
                    f"{type(exc).__name__}"
                )
                continue

            self.record_attempt(profile)

            self.stdout.write(
                self.style.SUCCESS(
                    f"@{profile.user.username}: "
                    f"{len(updated)} languages updated"
                )
            )

        self.stdout.write(f"PROFILES_PROCESSED={processed}")
        self.stdout.write(f"FAILURES={failures}")
        self.stdout.write(f"DRY_RUN={int(dry_run)}")

        if failures:
            raise CommandError(
                "One or more profiles failed localization."
            )
