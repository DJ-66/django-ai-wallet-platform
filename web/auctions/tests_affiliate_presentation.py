from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from . import tests_autopost_public_presentation as fixtures
from .affiliate_commissions import (
    _record_verified_event,
    completed_week_cutoff,
    settle_affiliate_week,
)
from .affiliate_presentation import wallet_affiliate_summary
from .ai_services.autopost_links import resolve_campaign_destination
from .autopost_public_presentation import recognize_public_autopost_ending
from .models import AffiliateCommission, BidWallet, WalletTransaction
from .utils import get_system_wallet


@override_settings(FANZ_AFFILIATE_PRESENTATION_ENABLED=True)
class AffiliateReferralTests(TestCase):

    def setUp(self):
        User = get_user_model()
        self.affiliate = User.objects.create_user(
            username="referral-creator",
        )
        self.wallet, _ = BidWallet.objects.get_or_create(
            user=self.affiliate,
        )
        self.wallet.referral_code = "AFFTEST01"
        self.wallet.pay_code = "PAYTEST01"
        self.wallet.credits = 0
        self.wallet.save()

    def link(self, campaign="founder", code="AFFTEST01"):
        return reverse(
            "affiliate_campaign",
            kwargs={
                "campaign": campaign,
                "referral_code": code,
            },
        )

    def test_three_campaigns_retain_destination(self):
        for campaign in ("founder", "credits", "autopost"):
            with self.subTest(campaign=campaign):
                response = self.client.get(self.link(campaign))

                self.assertRedirects(
                    response,
                    resolve_campaign_destination(campaign=campaign).url,
                    fetch_redirect_response=False,
                )
                self.assertEqual(
                    self.client.session["referral_code"],
                    self.wallet.referral_code,
                )

    def test_first_valid_campaign_referral_preserved(self):
        another = get_user_model().objects.create_user(
            username="other-referral-creator",
        )
        other, _ = BidWallet.objects.get_or_create(user=another)
        other.referral_code = "AFFTEST02"
        other.save(update_fields=["referral_code"])

        self.client.get(self.link())
        self.client.get(self.link(code=other.referral_code))

        self.assertEqual(
            self.client.session["referral_code"], "AFFTEST01"
        )

    def test_unknown_referral_does_not_change_session(self):
        self.client.get(self.link(code="UNKNOWN"))
        self.assertNotIn("referral_code", self.client.session)

    def test_unknown_campaign_rejected(self):
        response = self.client.get(self.link(campaign="custom"))

        self.assertRedirects(
            response,
            "https://fanz.to/auctions/tag/404/",
            fetch_redirect_response=False,
        )
        self.assertNotIn("referral_code", self.client.session)

    def test_unknown_campaign_view_raises_404(self):
        from django.http import Http404
        from django.test import RequestFactory
        from .affiliate_presentation import affiliate_campaign_redirect

        request = RequestFactory().get(
            self.link(campaign="custom")
        )

        with self.assertRaises(Http404):
            affiliate_campaign_redirect(
                request,
                campaign="custom",
                referral_code="AFFTEST01",
            )

    def test_existing_customer_not_reassigned(self):
        customer = get_user_model().objects.create_user(
            username="existing-referral-customer",
        )
        wallet, _ = BidWallet.objects.get_or_create(user=customer)

        self.client.force_login(customer)
        self.client.get(self.link())

        wallet.refresh_from_db()
        self.assertIsNone(wallet.referred_by_id)
        self.assertNotIn("referral_code", self.client.session)

    @override_settings(FANZ_AFFILIATE_PRESENTATION_ENABLED=False)
    def test_disabled_presentation_does_not_capture_referral(self):
        self.client.get(self.link())
        self.assertNotIn("referral_code", self.client.session)

    @patch("auctions.views.send_activation_email", return_value=1)
    def test_signup_consumes_campaign_referral(self, send_email):
        self.client.get(self.link("autopost"))

        response = self.client.post(reverse("signup"), {
            "username": "campaign-signup-customer",
            "email": "campaign-signup@example.com",
            "password": "SyntheticPassword-123!",
            "password_confirm": "SyntheticPassword-123!",
        })

        self.assertEqual(response.status_code, 200)

        customer = get_user_model().objects.get(
            username="campaign-signup-customer",
        )
        wallet = BidWallet.objects.get(user=customer)

        self.assertEqual(wallet.referred_by_id, self.affiliate.pk)
        self.assertFalse(customer.is_active)
        self.assertFalse(wallet.signup_bonus_given)
        send_email.assert_called_once()

    @override_settings(
        FANZ_AFFILIATE_ACCRUAL_ENABLED=True,
        FANZ_AFFILIATE_SETTLEMENT_ENABLED=True,
    )
    def test_wallet_pending_and_paid_are_separate(self):
        customer = get_user_model().objects.create_user(
            username="commission-summary-customer",
        )
        wallet, _ = BidWallet.objects.get_or_create(user=customer)
        wallet.referred_by = self.affiliate
        wallet.save(update_fields=["referred_by"])

        earning = _record_verified_event(
            source_kind="credit_purchase",
            source_id=1,
            customer_id=customer.pk,
            source_credits=101,
            node_commission_awarded=False,
        )

        AffiliateCommission.objects.filter(pk=earning.pk).update(
            earned_at=completed_week_cutoff() - timedelta(hours=1)
        )

        treasury = get_system_wallet()
        treasury.credits = 100
        treasury.save(update_fields=["credits"])

        settle_affiliate_week(self.affiliate.pk)

        before = WalletTransaction.objects.count()
        summary = wallet_affiliate_summary(self.affiliate)

        self.assertEqual(summary["referrals"], 1)
        self.assertEqual(summary["paid"], 10)
        self.assertEqual(summary["pending"], Decimal("0.10"))

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.credits, 10)
        self.assertEqual(WalletTransaction.objects.count(), before)

        self.client.force_login(self.affiliate)
        response = self.client.get(reverse("wallet"))

        self.assertContains(response, 'id="affiliate-earnings"')
        self.assertEqual(
            response.context["affiliate_summary"]["pending"],
            Decimal("0.10"),
        )


@override_settings(FANZ_AFFILIATE_PRESENTATION_ENABLED=True)
class AffiliateCampaignRenderingTests(SimpleTestCase):

    def test_approved_campaigns_and_custom_link(self):
        for campaign in ("founder", "credits", "autopost", "custom"):
            with self.subTest(campaign=campaign):
                post, publication, _ = (
                    fixtures.PublicAutoPostPresentationTests.fixture(
                        self, campaign,
                    )
                )

                original = post.content

                result = recognize_public_autopost_ending(
                    post=post,
                    publication=publication,
                    affiliate_code="AFFTEST01",
                )

                if campaign == "custom":
                    self.assertIn(publication.destination_url, result.suffix)
                    self.assertNotIn("/affiliate/", result.suffix)
                else:
                    link = reverse("affiliate_campaign", kwargs={
                        "campaign": campaign,
                        "referral_code": "AFFTEST01",
                    })
                    self.assertIn(link, result.suffix)

                self.assertEqual(post.content, original)

    def test_missing_referral_code_falls_back(self):
        post, publication, _ = (
            fixtures.PublicAutoPostPresentationTests.fixture(
                self, "credits",
            )
        )

        result = recognize_public_autopost_ending(
            post=post, publication=publication,
        )

        self.assertIn(publication.destination_url, result.suffix)

    def test_localized_wallet_labels(self):
        for lang, expected in [
            ("en", "Affiliate commissions"),
            ("es", "Comisiones de afiliados"),
            ("pt", "Comissões de afiliados"),
        ]:
            with translation.override(lang):
                self.assertEqual(
                    translation.gettext("Affiliate commissions"),
                    expected,
                )
