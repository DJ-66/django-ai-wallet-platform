from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from django.utils import timezone

from auctions.models import AutoPostConfiguration


class PublicAutoPostAuthorizationTests(SimpleTestCase):

    def test_legacy_defaults_are_preserved(self):
        config = AutoPostConfiguration(account_id=1)

        self.assertEqual(config.billing_mode, "legacy")
        self.assertFalse(config.enabled)
        self.assertIsNone(config.pay_per_post_authorized_at)

        config.clean()

    def test_public_activation_requires_authorization(self):
        config = AutoPostConfiguration(
            account_id=1,
            billing_mode="pay_per_post",
            interval_hours=24,
            enabled=True,
        )

        with self.assertRaises(ValidationError):
            config.clean()

    def test_public_activation_with_authorization(self):
        config = AutoPostConfiguration(
            account_id=1,
            billing_mode="pay_per_post",
            interval_hours=24,
            enabled=True,
            pay_per_post_authorized_at=timezone.now(),
        )

        config.clean()

    def test_public_interval_is_exactly_24_hours(self):
        for interval in (12, 36, 48, 72):
            with self.subTest(interval=interval):
                config = AutoPostConfiguration(
                    account_id=1,
                    billing_mode="pay_per_post",
                    interval_hours=interval,
                    enabled=True,
                    pay_per_post_authorized_at=timezone.now(),
                )

                with self.assertRaises(ValidationError):
                    config.clean()

    def test_public_billing_authorization_cannot_attach_to_legacy(self):
        config = AutoPostConfiguration(
            account_id=1,
            billing_mode="legacy",
            pay_per_post_authorized_at=timezone.now(),
        )

        with self.assertRaises(ValidationError):
            config.clean()

    def test_public_configuration_can_remain_disabled(self):
        config = AutoPostConfiguration(
            account_id=1,
            billing_mode="pay_per_post",
            interval_hours=24,
            enabled=False,
        )

        config.clean()
