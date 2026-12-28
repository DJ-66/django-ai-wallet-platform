import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from .models import BidWallet, WalletTransaction
from .wallet_provisioning import provision_wallet


class WalletProvisioningTests(TestCase):

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

        config = override_settings(
            MEDIA_ROOT=self.directory.name
        )
        config.enable()
        self.addCleanup(config.disable)

        self.user = get_user_model().objects.create_user(
            username="wallet-provisioning-test"
        )

    def test_missing_wallet_codes_and_qrs_are_provisioned(self):
        wallet = provision_wallet(self.user)

        self.assertTrue(wallet.pay_code)
        self.assertTrue(wallet.referral_code)

        root = Path(self.directory.name) / "qr_codes"

        self.assertTrue(
            (root / f"{wallet.wallet_code}.png").is_file()
        )
        self.assertTrue(
            (root / f"ref_{wallet.referral_code}.png").is_file()
        )

    def test_existing_credits_and_reward_flags_preserved(self):
        wallet, _ = BidWallet.objects.get_or_create(
            user=self.user
        )

        wallet.credits = 500
        wallet.signup_bonus_given = False
        wallet.referral_bonus_given = False
        wallet.save()

        before = WalletTransaction.objects.count()

        wallet = provision_wallet(self.user)

        self.assertEqual(wallet.credits, 500)
        self.assertFalse(wallet.signup_bonus_given)
        self.assertFalse(wallet.referral_bonus_given)
        self.assertEqual(
            WalletTransaction.objects.count(), before
        )

    def test_repeat_provisioning_preserves_codes_and_files(self):
        first = provision_wallet(self.user)

        root = Path(self.directory.name) / "qr_codes"

        files_before = {
            p.name: p.read_bytes()
            for p in root.glob("*.png")
        }

        second = provision_wallet(self.user)

        self.assertEqual(first.pay_code, second.pay_code)
        self.assertEqual(
            first.referral_code, second.referral_code
        )
        self.assertEqual(
            first.wallet_code, second.wallet_code
        )

        self.assertEqual(
            files_before,
            {
                p.name: p.read_bytes()
                for p in root.glob("*.png")
            },
        )

    def test_missing_qr_repaired_without_replacing_identity(self):
        first = provision_wallet(self.user)

        path = (
            Path(self.directory.name)
            / "qr_codes"
            / f"{first.wallet_code}.png"
        )

        path.unlink()

        second = provision_wallet(self.user)

        self.assertTrue(path.is_file())
        self.assertEqual(first.pay_code, second.pay_code)
        self.assertEqual(
            first.referral_code, second.referral_code
        )

    def test_inactive_account_rejected(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])

        with self.assertRaises(ValueError):
            provision_wallet(self.user)
