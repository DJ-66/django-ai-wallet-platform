from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.db import close_old_connections, connections
from django.test import (
    Client,
    TestCase,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from .models import BidWallet, WalletTransaction
from .signup_rewards import grant_signup_wallet_rewards
from .wallet_setup import generate_referral_code, provision_user_wallet


def make_accounts():
    User = get_user_model()

    referrer = User.objects.create_user(
        username="signup-safety-referrer",
    )

    customer = User.objects.create_user(
        username="signup-safety-customer",
        is_active=False,
    )

    referrer_wallet, _ = BidWallet.objects.get_or_create(
        user=referrer,
    )
    referrer_wallet.referral_code = "SAFETY001"
    referrer_wallet.credits = 0
    referrer_wallet.save()

    customer_wallet, _ = BidWallet.objects.get_or_create(
        user=customer,
    )

    return referrer_wallet, customer, customer_wallet


def award(customer):
    return grant_signup_wallet_rewards(
        user=customer,
        referral_code="SAFETY001",
        code_factory=generate_referral_code,
        signup_reference="Synthetic signup reward",
        referral_reference="Synthetic referral reward",
    )


class SignupRewardSafetyTests(TestCase):

    def setUp(self):
        self.parent, self.customer, self.wallet = make_accounts()

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)

        settings = override_settings(MEDIA_ROOT=temp.name)
        settings.enable()
        self.addCleanup(settings.disable)

    def assert_rewards(self, customer_amount, parent_amount):
        self.wallet.refresh_from_db()
        self.parent.refresh_from_db()

        self.assertEqual(self.wallet.credits, customer_amount)
        self.assertEqual(self.parent.credits, parent_amount)

    def test_signup_rewards_are_idempotent(self):
        _, first = award(self.customer)
        _, second = award(self.customer)

        self.assertTrue(first)
        self.assertFalse(second)
        self.assert_rewards(50, 50)

        self.assertTrue(self.wallet.signup_bonus_given)
        self.assertTrue(self.wallet.referral_bonus_given)
        self.assertEqual(self.wallet.referred_by_id, self.parent.user_id)

    def test_social_and_manual_paths_share_reward_flags(self):
        provision_user_wallet(
            self.customer,
            referral_code="SAFETY001",
        )

        award(self.customer)

        self.assert_rewards(50, 50)
        self.assertTrue(self.wallet.referral_bonus_given)

    def test_historical_incomplete_flags_do_not_backfill_rewards(self):
        self.wallet.signup_bonus_given = True
        self.wallet.referred_by_id = self.parent.user_id
        self.wallet.save()

        _, awarded = award(self.customer)

        self.assertFalse(awarded)
        self.assert_rewards(0, 0)

    def test_failed_reward_transaction_rolls_back(self):
        before = WalletTransaction.objects.count()

        with patch.object(
            WalletTransaction.objects,
            "create",
            side_effect=RuntimeError("Synthetic failure"),
        ):
            with self.assertRaises(RuntimeError):
                award(self.customer)

        self.assert_rewards(0, 0)

        self.assertFalse(self.wallet.signup_bonus_given)
        self.assertFalse(self.wallet.referral_bonus_given)
        self.assertEqual(WalletTransaction.objects.count(), before)

    def activation_url(self, token):
        return reverse(
            "activate",
            args=[
                urlsafe_base64_encode(force_bytes(self.customer.pk)),
                token,
            ],
        )

    def test_verified_activation_and_replay(self):
        self.wallet.referred_by_id = self.parent.user_id
        self.wallet.save(update_fields=["referred_by"])

        token = default_token_generator.make_token(self.customer)
        url = self.activation_url(token)

        response = self.client.get(url)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.client.session["_auth_user_id"],
            str(self.customer.pk),
        )

        self.customer.refresh_from_db()
        self.assertTrue(self.customer.is_active)
        self.assert_rewards(50, 50)

        independent_client = Client()
        independent_client.get(url)

        self.assertNotIn(
            "_auth_user_id",
            independent_client.session,
        )
        self.assert_rewards(50, 50)

    def test_active_account_requires_authentication(self):
        self.customer.is_active = True
        self.customer.save(update_fields=["is_active"])

        response = self.client.get(
            self.activation_url("invalid-test-token")
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assert_rewards(0, 0)


class ConcurrentSignupRewardTests(TransactionTestCase):

    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_rewards_paid_once(self):
        parent, customer, wallet = make_accounts()
        barrier = Barrier(2)

        def worker():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                _, awarded = award(customer)
                return awarded
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(worker)
                for _ in range(2)
            ]
            results = [
                future.result(timeout=30)
                for future in futures
            ]

        self.assertCountEqual(results, [True, False])

        parent.refresh_from_db()
        wallet.refresh_from_db()

        self.assertEqual(parent.credits, 50)
        self.assertEqual(wallet.credits, 50)
        self.assertTrue(wallet.referral_bonus_given)
