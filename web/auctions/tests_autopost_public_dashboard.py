"""Public AutoPoster dashboard and media isolation tests."""

import io
import os
import tempfile

from datetime import timedelta
from unittest.mock import patch

from PIL import Image

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from auctions.models import (
    AutoPostConfiguration,
    AutoPostEntitlement,
    AutoPostPublication,
    AutoPostPublicationBillingReceipt,
    BidWallet,
    PlatformMediaAsset,
    WalletTransaction,
)


@override_settings(AUTOPOST_COMMERCIAL_ENABLED=False)
class PublicDashboardTests(TestCase):

    def setUp(self):
        self.environment = patch.dict(os.environ, {
            "FANZ_AUTOPOST_PUBLIC_ENROLLMENT_ENABLED": "true",
            "FANZ_AUTOPOST_PUBLICATION_BILLING_ENABLED": "false",
            "FANZ_AUTOPOST_PUBLICATION_PILOT_IDS": "",
        })

        self.environment.start()
        self.addCleanup(self.environment.stop)

        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)

        media_settings = override_settings(
            MEDIA_ROOT=media.name,
        )

        media_settings.enable()
        self.addCleanup(media_settings.disable)

        User = get_user_model()

        self.account = User.objects.create_user(
            username="public_dashboard_test",
            is_active=True,
        )

        self.other = User.objects.create_user(
            username="other_dashboard_test",
            is_active=True,
        )

        self.wallet, _ = BidWallet.objects.get_or_create(
            user=self.account,
        )
        self.wallet.credits = 100
        self.wallet.save(update_fields=["credits"])

        self.url = reverse("autopost_subscription")
        self.transaction_count = WalletTransaction.objects.count()

        self.client.force_login(self.account)

    def enrollment_data(self, **overrides):
        data = {
            "action": "enroll",
            "confirmed": "on",
            "personality": "friendly",
            "approved_hashtags": (
                "Yoga, Wellness, Fitness, Mindfulness, "
                "Balance, Inspiration"
            ),
            "cta_every": "3",
        }

        data.update(overrides)
        return data

    def image(self, name="sample.png"):
        buffer = io.BytesIO()

        Image.new(
            "RGB",
            (96, 96),
            (40, 120, 90),
        ).save(buffer, format="PNG")

        return SimpleUploadedFile(
            name,
            buffer.getvalue(),
            content_type="image/png",
        )

    def upload(self, **overrides):
        data = {
            "action": "upload",
            "images": [self.image()],
        }

        data.update(overrides)
        return self.client.post(self.url, data)

    def assert_no_charge(self):
        self.wallet.refresh_from_db()

        self.assertEqual(self.wallet.credits, 100)
        self.assertEqual(
            WalletTransaction.objects.count(),
            self.transaction_count,
        )
        self.assertEqual(
            AutoPostPublicationBillingReceipt.objects.count(),
            0,
        )

    def test_guest_requires_login(self):
        self.client.logout()
        self.assertEqual(
            self.client.get(self.url).status_code,
            302,
        )

    def test_dashboard_read_only_and_not_cached(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            "auctions/autopost_public_dashboard.html",
        )
        self.assertEqual(response.context["fee"], 5)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(AutoPostConfiguration.objects.count(), 0)
        self.assertEqual(AutoPostPublication.objects.count(), 0)
        self.assert_no_charge()

    def test_enrollment_explicit_consent(self):
        self.assertEqual(self.upload().status_code, 302)
        response = self.client.post(
            self.url,
            self.enrollment_data(),
        )

        self.assertEqual(response.status_code, 302)

        config = AutoPostConfiguration.objects.get(
            account=self.account,
        )

        self.assertTrue(config.enabled)
        self.assertEqual(config.interval_hours, 24)
        self.assertEqual(config.personality, "friendly")
        self.assertEqual(config.billing_mode, "pay_per_post")

        self.assert_no_charge()

    def test_missing_consent_rejected(self):
        self.assertEqual(self.upload().status_code, 302)
        data = self.enrollment_data()
        data.pop("confirmed")

        response = self.client.post(self.url, data)

        self.assertEqual(response.status_code, 200)
        self.assertIn("confirmed", response.context["form"].errors)
        self.assertEqual(AutoPostConfiguration.objects.count(), 0)
        self.assert_no_charge()

    def test_submitted_account_and_interval_ignored(self):
        self.assertEqual(self.upload().status_code, 302)
        response = self.client.post(
            self.url,
            self.enrollment_data(
                account_id=self.other.pk,
                interval_hours=1,
            ),
        )

        self.assertEqual(response.status_code, 302)

        config = AutoPostConfiguration.objects.get(
            account=self.account,
        )

        self.assertEqual(config.interval_hours, 24)

        self.assertFalse(
            AutoPostConfiguration.objects.filter(
                account=self.other,
            ).exists()
        )

    def test_upload_before_enrollment(self):
        response = self.upload()

        self.assertEqual(response.status_code, 302)

        asset = PlatformMediaAsset.objects.get(
            account=self.account,
        )

        self.assertTrue(asset.is_active)
        self.assertTrue(
            asset.image.storage.exists(asset.image.name)
        )

        with asset.image.open("rb") as uploaded:
            with Image.open(uploaded) as result:
                self.assertEqual(result.format, "WEBP")

        self.assertEqual(AutoPostConfiguration.objects.count(), 0)
        self.assertEqual(AutoPostPublication.objects.count(), 0)
        self.assert_no_charge()

    def test_duplicate_upload_skipped(self):
        self.assertEqual(self.upload().status_code, 302)

        self.assertEqual(
            self.upload(
                images=[self.image("renamed.png")],
            ).status_code,
            302,
        )

        self.assertEqual(
            PlatformMediaAsset.objects.filter(
                account=self.account,
            ).count(),
            1,
        )

        self.assert_no_charge()

    def test_invalid_image_rejected(self):
        bad = SimpleUploadedFile(
            "invalid.png",
            b"not a valid image",
            content_type="image/png",
        )

        response = self.upload(images=[bad])

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["media_form"].errors)
        self.assertEqual(PlatformMediaAsset.objects.count(), 0)
        self.assert_no_charge()

    def test_batch_count_limit(self):
        for count in (11, 31):
            response = self.upload(
                images=[self.image(f"image-{i}.png") for i in range(count)]
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn("images", response.context["media_form"].errors)
            self.assertEqual(PlatformMediaAsset.objects.count(), 0)

        self.assert_no_charge()

    def test_successive_ten_image_batches(self):
        for offset in (0, 10):
            images = []

            for index in range(offset, offset + 10):
                buffer = io.BytesIO()
                Image.new(
                    "RGB", (96, 96), (index, 120, 90)
                ).save(buffer, format="PNG")

                images.append(SimpleUploadedFile(
                    f"image-{index}.png",
                    buffer.getvalue(),
                    content_type="image/png",
                ))

            self.assertEqual(self.upload(images=images).status_code, 302)

        self.assertEqual(
            PlatformMediaAsset.objects.filter(account=self.account).count(),
            20,
        )
        self.assert_no_charge()

    def test_public_media_size_limits_preserved(self):
        from django.utils.datastructures import MultiValueDict
        from auctions.forms_autopost_public import PublicAutoPostMediaForm

        for count, size, expected in (
            (7, 9 * 1024 * 1024, "60 MB"),
            (1, 10 * 1024 * 1024 + 1, "10 MB"),
        ):
            images = [self.image() for _ in range(count)]

            for image in images:
                image.size = size

            form = PublicAutoPostMediaForm(
                {},
                MultiValueDict({"images": images}),
            )

            self.assertFalse(form.is_valid())
            self.assertIn(expected, str(form.errors["images"]))

    @override_settings(
        FANZ_AFFILIATE_ACCRUAL_ENABLED=True,
        FANZ_AFFILIATE_PRESENTATION_ENABLED=True,
        FANZ_AFFILIATE_SETTLEMENT_ENABLED=False,
    )
    def test_affiliate_campaign_labels(self):
        from django.utils.translation import override
        from auctions.forms_autopost_public import PublicAutoPostForm

        for language in ("en", "es", "pt", "pt-br"):
            with override(language):
                form = PublicAutoPostForm(
                    self.enrollment_data(
                        enabled_campaigns=["founder", "credits", "autopost"],
                    )
                )

                choices = dict(form.fields["enabled_campaigns"].choices)

                self.assertIn("10%", str(choices["founder"]))
                self.assertIn("10%", str(choices["credits"]))
                self.assertIn("1 CR", str(choices["autopost"]))
                self.assertTrue(form.fields["enabled_campaigns"].help_text)
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(
                    form.cleaned_data["enabled_campaigns"],
                    ["founder", "credits", "autopost"],
                )

    @override_settings(FANZ_AFFILIATE_ACCRUAL_ENABLED=False)
    def test_disabled_affiliate_accrual_hides_reward_claims(self):
        from auctions.forms_autopost_public import PublicAutoPostForm

        form = PublicAutoPostForm()
        choices = dict(form.fields["enabled_campaigns"].choices)

        self.assertNotIn("10%", str(choices["founder"]))
        self.assertNotIn("1 CR", str(choices["autopost"]))

    def test_billing_checkbox_precedes_label(self):
        response = self.client.get(self.url)
        content = response.content.decode(response.charset)

        section = content.split(
            'id="ap-billing-authorization"', 1
        )[1].split("</section>", 1)[0]

        self.assertLess(
            section.index('name="confirmed"'),
            section.index('for="id_confirmed"'),
        )
        self.assertIn('class="ap-billing-consent"', section)
        self.assertIn('form="ap-publishing-form"', section)
        self.assert_no_charge()

    def test_upload_account_override_ignored(self):
        response = self.upload(account_id=self.other.pk)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            PlatformMediaAsset.objects.filter(
                account=self.account,
            ).exists()
        )
        self.assertFalse(
            PlatformMediaAsset.objects.filter(
                account=self.other,
            ).exists()
        )

    def test_cannot_modify_another_accounts_image(self):
        asset = PlatformMediaAsset.objects.create(
            account=self.other,
            sha256="b" * 64,
            image="test/other-image.webp",
            display_order=0,
            is_active=True,
        )

        response = self.client.post(self.url, {
            "action": "media_state",
            "asset_id": asset.pk,
            "state": "deactivate",
            "account_id": self.other.pk,
        })

        self.assertEqual(response.status_code, 404)

        asset.refresh_from_db()
        self.assertTrue(asset.is_active)

    def test_deactivation_preserves_file(self):
        self.upload()

        asset = PlatformMediaAsset.objects.get(
            account=self.account,
        )

        name = asset.image.name

        for state, expected in (
            ("deactivate", False),
            ("deactivate", False),
            ("activate", True),
        ):
            response = self.client.post(self.url, {
                "action": "media_state",
                "asset_id": asset.pk,
                "state": state,
            })

            self.assertEqual(response.status_code, 302)

            asset.refresh_from_db()
            self.assertEqual(asset.is_active, expected)
            self.assertEqual(asset.image.name, name)
            self.assertTrue(asset.image.storage.exists(name))

        self.assert_no_charge()

    def test_library_pagination_and_account_scope(self):
        PlatformMediaAsset.objects.bulk_create([
            PlatformMediaAsset(
                account=self.account,
                sha256=f"{index:064x}",
                image=f"test/image-{index}.webp",
                display_order=index,
                is_active=True,
            )
            for index in range(25)
        ])

        PlatformMediaAsset.objects.create(
            account=self.other,
            sha256="f" * 64,
            image="test/other-image.webp",
            display_order=0,
            is_active=True,
        )

        first = self.client.get(self.url)
        second = self.client.get(self.url, {"page": 2})

        self.assertEqual(first.context["total_media_count"], 25)
        self.assertEqual(len(first.context["media_page"]), 24)
        self.assertEqual(len(second.context["media_page"]), 1)

        for response in (first, second):
            self.assertTrue(all(
                asset.account_id == self.account.pk
                for asset in response.context["media_page"]
            ))

    def test_csrf_required_for_customer_actions(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.account)

        response = client.post(
            self.url,
            self.enrollment_data(),
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(AutoPostConfiguration.objects.count(), 0)
        self.assert_no_charge()

    def test_pause_remains_available_when_enrollment_closed(self):
        self.assertEqual(self.upload().status_code, 302)
        self.client.post(self.url, self.enrollment_data())

        with patch.dict(os.environ, {
            "FANZ_AUTOPOST_PUBLIC_ENROLLMENT_ENABLED": "false",
        }):
            response = self.client.post(
                self.url,
                {"action": "pause"},
            )

        self.assertEqual(response.status_code, 302)

        config = AutoPostConfiguration.objects.get(
            account=self.account,
        )

        self.assertFalse(config.enabled)
        self.assertIsNone(config.pay_per_post_authorized_at)
        self.assert_no_charge()

    @override_settings(AUTOPOST_COMMERCIAL_ENABLED=True)
    def test_legacy_entitlement_route_preserved(self):
        now = timezone.now()

        AutoPostEntitlement.objects.create(
            account=self.account,
            source=AutoPostEntitlement.SOURCE_PILOT,
            reference="dashboard-legacy-pilot",
            starts_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(days=30),
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            "auctions/autopost_subscription.html",
        )

        self.assert_no_charge()


    def test_flexible_hashtag_separators(self):
        self.assertEqual(self.upload().status_code, 302)
        response = self.client.post(
            self.url,
            self.enrollment_data(
                approved_hashtags=(
                    "#hot #404, #PY\n"
                    "#DOMME, #Ebook #tribute"
                ),
            ),
        )

        self.assertEqual(response.status_code, 302)

        config = AutoPostConfiguration.objects.get(
            account=self.account,
        )

        self.assertEqual(
            config.approved_hashtags,
            ["hot", "404", "PY", "DOMME", "Ebook", "tribute"],
        )
        self.assert_no_charge()

    def test_duplicate_hashtags_remain_rejected(self):
        self.assertEqual(self.upload().status_code, 302)
        response = self.client.post(
            self.url,
            self.enrollment_data(
                approved_hashtags=(
                    "#hot #HOT, #404 #PY #DOMME #Ebook #tribute"
                ),
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "approved_hashtags",
            response.context["form"].errors,
        )
        self.assertFalse(AutoPostConfiguration.objects.exists())
        self.assert_no_charge()

    def test_successful_save_clears_browser_draft_once(self):
        self.assertEqual(self.upload().status_code, 302)
        response = self.client.post(
            self.url,
            self.enrollment_data(),
        )

        self.assertEqual(response.status_code, 302)

        first = self.client.get(self.url)
        self.assertTrue(first.context["clear_draft"])

        second = self.client.get(self.url)
        self.assertFalse(second.context["clear_draft"])
        self.assert_no_charge()


    def test_authorization_follows_media_and_requires_image(self):
        response = self.client.get(self.url)
        content = response.content.decode()

        self.assertTrue(response.context["activation_needs_image"])
        self.assertLess(
            content.index('id="ap-publishing-form"'),
            content.index('id="ap-media-library"'),
        )
        self.assertLess(
            content.index('id="ap-media-library"'),
            content.index('id="ap-billing-authorization"'),
        )

        from html.parser import HTMLParser

        class Controls(HTMLParser):
            def __init__(self):
                super().__init__()
                self.elements = []

            def handle_starttag(self, tag, attrs):
                self.elements.append((tag, dict(attrs)))

        parser = Controls()
        parser.feed(content)

        consent = [
            attrs for tag, attrs in parser.elements
            if tag == "input" and attrs.get("name") == "confirmed"
        ]

        buttons = [
            attrs for tag, attrs in parser.elements
            if tag == "button"
            and attrs.get("id") == "ap-enable-autoposter"
        ]

        self.assertEqual(len(consent), 1)
        self.assertEqual(consent[0]["form"], "ap-publishing-form")
        self.assertNotIn("checked", consent[0])

        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0]["form"], "ap-publishing-form")
        self.assertIn("disabled", buttons[0])

        rejected = self.client.post(self.url, self.enrollment_data())

        self.assertEqual(rejected.status_code, 200)
        self.assertTrue(rejected.context["form"].non_field_errors())
        self.assertFalse(AutoPostConfiguration.objects.exists())
        self.assert_no_charge()

        self.assertEqual(self.upload().status_code, 302)

        response = self.client.get(self.url)
        self.assertFalse(response.context["activation_needs_image"])

        accepted = self.client.post(self.url, self.enrollment_data())
        self.assertEqual(accepted.status_code, 302)
        self.assert_no_charge()

    def test_seventh_approved_hashtag_rejected(self):
        self.assertEqual(self.upload().status_code, 302)

        response = self.client.post(
            self.url,
            self.enrollment_data(
                approved_hashtags=(
                    "Yoga Wellness Fitness Mindfulness "
                    "Balance Inspiration Extra"
                ),
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("approved_hashtags", response.context["form"].errors)
        self.assertFalse(AutoPostConfiguration.objects.exists())
        self.assert_no_charge()


    def test_hashtag_separator_and_unicode_validation(self):
        from auctions.forms_autopost_public import PublicAutoPostForm

        for value, expected in (
            ("one two,three four five six", True),
            ("###One #two #three #four #five #six", True),
            ("one two three four five\u0085six", True),
            ("one two three four five \u212a", False),
            ("one two three four five\ufeffsix", False),
            ("one two three four five", False),
            ("one two three four five six seven", False),
            ("one ONE three four five six", False),
            ("one two three four five #", False),
            ("one two three four five a-b", False),
        ):
            with self.subTest(value=value):
                form = PublicAutoPostForm(
                    self.enrollment_data(approved_hashtags=value)
                )
                self.assertEqual(form.is_valid(), expected)
