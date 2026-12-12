from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.test import TestCase
from django.utils import timezone

from auctions.models import (
    UserProfile,
    UserProfileLocalizationState,
)


PATCH_TARGET = (
    "auctions.management.commands.localize_profiles."
    "localize_public_profile"
)


class ProfileLocalizationRetryTests(TestCase):

    def setUp(self):
        self.profile = self.create_profile("retrycreator")

    def create_profile(self, username):
        user = get_user_model().objects.create_user(
            username=username
        )
        profile, _ = UserProfile.objects.get_or_create(
            user=user
        )
        profile.display_name = "Music Creator"
        profile.save()
        return profile

    def run_command(self, **kwargs):
        output = StringIO()
        call_command(
            "localize_profiles",
            stdout=output,
            stderr=StringIO(),
            **kwargs,
        )
        return output.getvalue()

    def state(self):
        return UserProfileLocalizationState.objects.get(
            profile=self.profile
        )

    def fail_attempt(self):
        with patch(
            PATCH_TARGET,
            side_effect=RuntimeError("Synthetic failure"),
        ):
            with self.assertRaises(CommandError):
                self.run_command(username="retrycreator")

    def test_first_failure_records_cooldown(self):
        self.fail_attempt()
        state = self.state()

        self.assertEqual(state.attempt_count, 1)
        self.assertEqual(state.last_error, "RuntimeError")
        self.assertEqual(
            state.next_retry_at - state.last_attempt_at,
            timedelta(minutes=30),
        )

    def test_cooldown_prevents_inference(self):
        self.fail_attempt()

        with patch(PATCH_TARGET) as provider:
            self.run_command(username="retrycreator")
            provider.assert_not_called()

    def test_second_failure_doubles_cooldown(self):
        self.fail_attempt()
        UserProfileLocalizationState.objects.filter(
            profile=self.profile
        ).update(next_retry_at=timezone.now())

        self.fail_attempt()
        state = self.state()

        self.assertEqual(state.attempt_count, 2)
        self.assertEqual(
            state.next_retry_at - state.last_attempt_at,
            timedelta(minutes=60),
        )

    def test_retry_delay_capped_at_24_hours(self):
        UserProfileLocalizationState.objects.create(
            profile=self.profile,
            attempt_count=10,
            next_retry_at=timezone.now(),
        )

        self.fail_attempt()
        state = self.state()

        self.assertEqual(
            state.next_retry_at - state.last_attempt_at,
            timedelta(hours=24),
        )

    def test_success_resets_retry_state(self):
        UserProfileLocalizationState.objects.create(
            profile=self.profile,
            attempt_count=3,
            last_error="RuntimeError",
            next_retry_at=timezone.now(),
        )

        with patch(PATCH_TARGET, return_value=["es"]):
            self.run_command(username="retrycreator")

        state = self.state()

        self.assertEqual(state.attempt_count, 0)
        self.assertEqual(state.last_error, "")
        self.assertIsNone(state.next_retry_at)

    def test_failed_profile_does_not_block_fresh_work(self):
        self.fail_attempt()
        fresh = self.create_profile("freshcreator")

        with patch(
            PATCH_TARGET, return_value=["es"]
        ) as provider:
            self.run_command(limit=1)

        provider.assert_called_once()
        self.assertEqual(
            provider.call_args.args[0].pk,
            fresh.pk,
        )

    def test_retry_slot_preserved(self):
        UserProfileLocalizationState.objects.create(
            profile=self.profile,
            attempt_count=1,
            next_retry_at=timezone.now(),
        )

        self.create_profile("freshcreator")
        self.create_profile("anothercreator")

        with patch(
            PATCH_TARGET, return_value=["es"]
        ) as provider:
            self.run_command(limit=2)

        ids = [
            call.args[0].pk
            for call in provider.call_args_list
        ]

        self.assertEqual(len(ids), 2)
        self.assertIn(self.profile.pk, ids)

    def test_dry_run_never_calls_provider(self):
        before = UserProfileLocalizationState.objects.count()

        with patch(PATCH_TARGET) as provider:
            output = self.run_command(
                username="retrycreator",
                dry_run=True,
            )
            provider.assert_not_called()

        self.assertIn("DRY_RUN=1", output)
        self.assertEqual(
            UserProfileLocalizationState.objects.count(),
            before,
        )

    def test_status_reports_pending_and_cooldown(self):
        self.fail_attempt()

        with patch(PATCH_TARGET) as provider:
            output = self.run_command(
                username="retrycreator",
                status=True,
            )
            provider.assert_not_called()

        self.assertIn("TOTAL_PROFILES=1", output)
        self.assertIn("PENDING_PROFILES=1", output)
        self.assertIn("RETRY_COOLDOWN=1", output)
        self.assertIn("ELIGIBLE_PROFILES=0", output)
        self.assertIn("MODE=STATUS_ONLY", output)

    def test_inactive_account_not_processed(self):
        user = self.profile.user
        user.is_active = False
        user.save(update_fields=["is_active"])

        with patch(PATCH_TARGET) as provider:
            self.run_command()
            provider.assert_not_called()

    def test_source_edit_bypasses_cooldown(self):
        self.fail_attempt()

        self.profile.bio = "Updated creator biography."
        self.profile.save(update_fields=["bio"])

        with patch(
            PATCH_TARGET, return_value=["es"]
        ) as provider:
            self.run_command(username="retrycreator")
            provider.assert_called_once()

    def test_unrelated_edit_preserves_cooldown(self):
        self.fail_attempt()

        self.profile.location = "Paraguay"
        self.profile.save(update_fields=["location"])

        with patch(PATCH_TARGET) as provider:
            self.run_command(username="retrycreator")
            provider.assert_not_called()

    def test_changed_source_restarts_backoff(self):
        self.fail_attempt()

        self.profile.display_name = "New Creator Name"
        self.profile.save(update_fields=["display_name"])

        self.fail_attempt()

        state = self.state()

        self.assertEqual(state.attempt_count, 1)
        self.assertEqual(
            state.next_retry_at - state.last_attempt_at,
            timedelta(minutes=30),
        )

    def test_status_recognizes_changed_source(self):
        self.fail_attempt()

        self.profile.bio = "Updated public biography."
        self.profile.save(update_fields=["bio"])

        with patch(PATCH_TARGET) as provider:
            output = self.run_command(
                username="retrycreator",
                status=True,
            )
            provider.assert_not_called()

        self.assertIn("RETRY_COOLDOWN=0", output)
        self.assertIn("ELIGIBLE_PROFILES=1", output)

    def test_unchanged_source_fingerprint_preserved(self):
        self.fail_attempt()

        before = self.state()

        with patch(PATCH_TARGET) as provider:
            self.run_command(
                username="retrycreator",
                dry_run=True,
            )
            provider.assert_not_called()

        after = self.state()

        self.assertTrue(before.source_fingerprint)
        self.assertEqual(
            before.source_fingerprint,
            after.source_fingerprint,
        )
        self.assertEqual(
            before.next_retry_at,
            after.next_retry_at,
        )
        self.assertEqual(
            before.attempt_count,
            after.attempt_count,
        )
