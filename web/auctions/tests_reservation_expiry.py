from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from auctions.models import (
    BidWallet,
    FounderAccount,
    FounderCart,
    FounderCartItem,
    FounderVendingHold,
    PaymentIntent,
)


class ReservationExpiryTests(TestCase):

    def setUp(self):
        self.now = timezone.now()

        self.buyer = get_user_model().objects.create_user(
            username="expiry-fixture-owner"
        )

        self.wallet, _ = BidWallet.objects.get_or_create(
            user=self.buyer
        )

        self.wallet.credits = 1000
        self.wallet.save(update_fields=["credits"])

        self.cart = FounderCart.objects.create(
            purchaser=self.buyer
        )

    def reservation(
        self, handle, expired=True,
        method=FounderCartItem.PAYMENT_CREDITS,
        held=True
    ):
        asset = FounderAccount.objects.create(
            handle=handle,
            status=FounderAccount.STATUS_RESERVED,
        )

        item = FounderCartItem.objects.create(
            cart=self.cart,
            wanted_handle=handle,
            budget_credits=300,
            list_price_credits=200,
            payment_method=method,
            status=FounderCartItem.STATUS_QUOTED,
            quoted_at=self.now-timedelta(hours=2),
            reservation_expires_at=self.now+timedelta(
                hours=-1 if expired else 1
            ),
        )

        hold = None

        if held:
            hold = FounderVendingHold.objects.create(
                cart_item=item,
                wallet=self.wallet,
                amount_credits=300,
                status=FounderVendingHold.STATUS_HELD,
            )

        return asset, item, hold

    def expire(self):
        call_command(
            "expire_founder_credit_reservations",
            stdout=StringIO(),
        )

        self.wallet.refresh_from_db()

    def test_expired_credits_return_exactly_once(self):
        asset, item, hold = self.reservation("z8q")

        self.expire()

        asset.refresh_from_db()
        item.refresh_from_db()
        hold.refresh_from_db()

        self.assertEqual(self.wallet.credits, 1300)
        self.assertEqual(item.status, item.STATUS_EXPIRED)
        self.assertEqual(hold.status, hold.STATUS_RELEASED)
        self.assertEqual(asset.status, asset.STATUS_AVAILABLE)

        self.expire()

        self.assertEqual(self.wallet.credits, 1300)

    def test_unexpired_reservation_preserved(self):
        asset, item, hold = self.reservation(
            "z8r", expired=False
        )

        self.expire()

        item.refresh_from_db()
        hold.refresh_from_db()
        asset.refresh_from_db()

        self.assertEqual(self.wallet.credits, 1000)
        self.assertEqual(item.status, item.STATUS_QUOTED)
        self.assertEqual(hold.status, hold.STATUS_HELD)
        self.assertEqual(asset.status, asset.STATUS_RESERVED)

    def test_external_payment_reservations_preserved(self):
        for handle, method in [
            ("z8b", FounderCartItem.PAYMENT_BTC),
            ("z8d", FounderCartItem.PAYMENT_DOGE),
            ("z8s", FounderCartItem.PAYMENT_SUI),
        ]:
            self.reservation(
                handle, method=method, held=False
            )

        self.expire()

        self.assertEqual(self.wallet.credits, 1000)
        self.assertEqual(
            self.cart.items.filter(
                status=FounderCartItem.STATUS_QUOTED
            ).count(),
            3,
        )

    def test_missing_hold_does_not_block_valid_refund(self):
        _, invalid, _ = self.reservation(
            "z8m", held=False
        )

        self.reservation("z8v")

        self.expire()

        invalid.refresh_from_db()

        self.assertEqual(self.wallet.credits, 1300)
        self.assertEqual(invalid.status, invalid.STATUS_QUOTED)

    def test_linked_payment_intent_preserved(self):
        asset, item, hold = self.reservation("z8p")

        item.payment_intent = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="founder_purchase",
            status="created",
            amount=Decimal("10.00"),
            currency="USD",
            settlement_source=PaymentIntent.SETTLEMENT_BTCPAY,
            metadata={},
        )

        item.save(update_fields=["payment_intent"])

        self.expire()

        item.refresh_from_db()
        hold.refresh_from_db()
        asset.refresh_from_db()

        self.assertEqual(self.wallet.credits, 1000)
        self.assertEqual(item.status, item.STATUS_QUOTED)
        self.assertEqual(hold.status, hold.STATUS_HELD)
        self.assertEqual(asset.status, asset.STATUS_RESERVED)
