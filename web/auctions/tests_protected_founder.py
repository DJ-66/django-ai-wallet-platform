from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from auctions.founder_cart_services import (
    FounderCartError,
    add_founder_cart_item,
    create_founder_vending_reservation,
)
from auctions.founder_services import (
    PROTECTED_FOUNDER_HANDLES,
    close_founder_blind_listing,
    is_protected_founder,
    place_founder_blind_bid,
    create_founder_listing,
    purchase_tienda_fixed_listing,
    transfer_founder_ownership,
)
from auctions.models import (
    BidWallet,
    FounderAccount,
    FounderBid,
    FounderCartItem,
    FounderCreditHold,
    FounderListing,
)


class ProtectedFounderTests(TestCase):
    def setUp(self):
        User = get_user_model()

        self.dj = User.objects.create_user(
            username="DJ",
            password="test",
        )
        self.platform = User.objects.create_user(
            username="platform",
            password="test",
        )
        self.buyer = User.objects.create_user(
            username="buyer",
            password="test",
        )

        BidWallet.objects.create(
            user=self.dj,
            credits=100_000,
        )
        BidWallet.objects.create(
            user=self.platform,
            credits=0,
        )
        BidWallet.objects.create(
            user=self.buyer,
            credits=200_000,
        )

    def test_dj_cannot_be_listed_p2p(self):
        founder = FounderAccount.objects.create(
            handle="dj",
            owner_root=self.dj,
            current_account=self.dj,
            status=FounderAccount.STATUS_OWNED,
        )

        with self.assertRaises(ValidationError):
            create_founder_listing(
                founder_account=founder,
                seller=self.dj,
                sale_type=FounderListing.SALE_FIXED,
                fixed_price_credits=100_000,
            )

        self.assertFalse(
            FounderListing.objects.filter(
                founder_account=founder,
                status=FounderListing.STATUS_ACTIVE,
            ).exists()
        )

    def test_dj_cannot_transfer_ownership(self):
        founder = FounderAccount.objects.create(
            handle="dj",
            owner_root=self.dj,
            current_account=self.dj,
            status=FounderAccount.STATUS_OWNED,
        )

        with self.assertRaises(ValidationError):
            transfer_founder_ownership(
                founder_account=founder,
                buyer=self.buyer,
                sale_price_credits=1_000,
            )

        founder.refresh_from_db()

        self.assertEqual(
            founder.owner_root_id,
            self.dj.pk,
        )

    def test_stale_dj_tienda_listing_cannot_be_purchased(self):
        founder = FounderAccount.objects.create(
            handle="dj",
            owner_root=self.platform,
            status=FounderAccount.STATUS_LISTED,
        )

        listing = FounderListing.objects.create(
            founder_account=founder,
            seller_root=self.platform,
            listing_source=FounderListing.SOURCE_TIENDA,
            tienda_lane=FounderListing.TIENDA_FIXED,
            sale_type=FounderListing.SALE_FIXED,
            fixed_price_credits=100_000,
            status=FounderListing.STATUS_ACTIVE,
        )

        before = self.buyer.bidwallet.credits

        with self.assertRaises(ValidationError):
            purchase_tienda_fixed_listing(
                listing=listing,
                buyer=self.buyer,
            )

        founder.refresh_from_db()
        listing.refresh_from_db()
        self.buyer.bidwallet.refresh_from_db()

        self.assertEqual(
            founder.owner_root_id,
            self.platform.pk,
        )
        self.assertEqual(
            listing.status,
            FounderListing.STATUS_ACTIVE,
        )
        self.assertEqual(
            self.buyer.bidwallet.credits,
            before,
        )

    def test_sui_protected_and_removed_from_curated_inventory(self):
        from auctions.management.commands.replenish_founder_tienda import (
            BLIND_HANDLES,
            BLIND_RESERVE_HANDLES,
        )

        self.assertIn("sui", PROTECTED_FOUNDER_HANDLES)
        self.assertIn("dj", PROTECTED_FOUNDER_HANDLES)
        self.assertNotIn("sui", BLIND_HANDLES + BLIND_RESERVE_HANDLES)
        self.assertTrue(is_protected_founder(FounderAccount(handle="SUI")))

    def test_sui_stale_blind_listing_rejects_new_bid_without_charge(self):
        founder = FounderAccount.objects.create(
            handle="sui",
            owner_root=self.platform,
            status=FounderAccount.STATUS_LISTED,
        )
        listing = FounderListing.objects.create(
            founder_account=founder,
            seller_root=self.platform,
            listing_source=FounderListing.SOURCE_TIENDA,
            tienda_lane=FounderListing.TIENDA_BLIND,
            sale_type=FounderListing.SALE_BLIND,
            minimum_bid_credits=500,
            starts_at=timezone.now() - timedelta(hours=1),
            ends_at=timezone.now() + timedelta(hours=1),
        )
        before = self.buyer.bidwallet.credits
        with self.assertRaises(ValidationError):
            place_founder_blind_bid(
                listing=listing,
                bidder=self.buyer,
                amount_credits=500,
            )
        self.buyer.bidwallet.refresh_from_db()
        self.assertEqual(self.buyer.bidwallet.credits, before)
        self.assertFalse(FounderBid.objects.filter(listing=listing).exists())
        self.assertFalse(FounderCreditHold.objects.filter(bid__listing=listing).exists())

    def test_sui_new_vending_reservation_or_cart_item_rejected(self):
        before = self.buyer.bidwallet.credits
        for handle in ("sui", "@SUI"):
            for service in (add_founder_cart_item, create_founder_vending_reservation):
                with self.subTest(handle=handle, service=service.__name__):
                    with self.assertRaises(FounderCartError):
                        service(purchaser=self.buyer, wanted_handle=handle,
                                budget_credits=10000)
        self.buyer.bidwallet.refresh_from_db()
        self.assertEqual(self.buyer.bidwallet.credits, before)
        self.assertFalse(FounderCartItem.objects.filter(wanted_handle="sui").exists())

    def test_funded_stale_sui_listing_requires_operator_resolution(self):
        founder = FounderAccount.objects.create(
            handle="sui",
            owner_root=self.platform,
            status=FounderAccount.STATUS_LISTED,
        )
        listing = FounderListing.objects.create(
            founder_account=founder,
            seller_root=self.platform,
            listing_source=FounderListing.SOURCE_TIENDA,
            tienda_lane=FounderListing.TIENDA_BLIND,
            sale_type=FounderListing.SALE_BLIND,
            minimum_bid_credits=500,
            starts_at=timezone.now() - timedelta(hours=2),
            ends_at=timezone.now() - timedelta(hours=1),
        )
        bid = FounderBid.objects.create(
            listing=listing,
            bidder_root=self.buyer,
            amount_credits=500,
            status=FounderBid.STATUS_ACTIVE,
        )
        wallet = self.buyer.bidwallet
        wallet.credits -= 500
        wallet.save(update_fields=["credits"])
        hold = FounderCreditHold.objects.create(
            bid=bid,
            wallet=wallet,
            amount_credits=500,
            status=FounderCreditHold.STATUS_HELD,
        )
        before = wallet.credits
        with self.assertRaises(ValidationError):
            close_founder_blind_listing(listing=listing)
        founder.refresh_from_db()
        listing.refresh_from_db()
        bid.refresh_from_db()
        hold.refresh_from_db()
        wallet.refresh_from_db()
        self.assertEqual(founder.owner_root, self.platform)
        self.assertEqual(listing.status, FounderListing.STATUS_ACTIVE)
        self.assertEqual(bid.status, FounderBid.STATUS_ACTIVE)
        self.assertEqual(hold.status, FounderCreditHold.STATUS_HELD)
        self.assertEqual(wallet.credits, before)

    # Historical fixtures deliberately bypass today's creation guards.
    def _task4_item(self, handle="sui", method="credits", **fields):
        from auctions.models import FounderCart
        return FounderCartItem.objects.create(
            cart=FounderCart.objects.create(purchaser=self.buyer),
            wanted_handle=handle,
            budget_credits=700,
            list_price_credits=500,
            payment_method=method,
            status=FounderCartItem.STATUS_QUOTED,
            quoted_at=timezone.now(),
            reservation_expires_at=timezone.now() + timedelta(hours=1),
            **fields,
        )

    def _task4_hold(self, item):
        from auctions.models import FounderVendingHold
        wallet = self.buyer.bidwallet
        wallet.refresh_from_db()
        wallet.credits -= item.budget_credits
        wallet.save(update_fields=["credits"])
        return FounderVendingHold.objects.create(
            cart_item=item, wallet=wallet, amount_credits=item.budget_credits,
        )

    def _task4_intent(self, method, *, item=None, listing=None, settled=True):
        from auctions.models import PaymentIntent
        metadata = {
            # A mislabeled legacy snapshot must not bypass the durable relation.
            "wanted_handle": "oldx",
            "payment_method": method,
            "list_price_credits": 500,
        }
        if item:
            metadata["founder_cart_item_id"] = item.pk
        if listing:
            metadata.update(
                purchase_channel="p2p", founder_listing_id=listing.pk,
                founder_account_id=listing.founder_account_id,
                seller_root_id=listing.seller_root_id,
            )
        if method == "sui":
            metadata.update(
                sui_required_mist="1000000000",
                sui_recipient_address="0x" + "a" * 64,
                sui_payment_address="0x" + "a" * 64,
                sui_quote_expires_at=(timezone.now() + timedelta(hours=1)).isoformat(),
            )
        ref = "protected-test-" + method + ("-vending" if item else "-p2p")
        intent = PaymentIntent.objects.create(
            user=self.buyer, purpose="founder_purchase", amount="25.00",
            status="settled" if settled else "created",
            settlement_source="sui" if method == "sui" else "btcpay",
            settlement_reference=ref if method == "sui" and settled else "",
            btcpay_invoice_id=ref if method != "sui" and settled else None,
            paid_at=timezone.now() if settled else None,
            metadata=metadata,
        )
        if item:
            item.payment_intent = intent
            item.save(update_fields=["payment_intent"])
        return intent

    def _task4_listing(self):
        founder = FounderAccount.objects.create(
            handle="sui", owner_root=self.platform, status=FounderAccount.STATUS_LISTED,
        )
        return FounderListing.objects.create(
            founder_account=founder, seller_root=self.platform,
            listing_source=FounderListing.SOURCE_P2P,
            sale_type=FounderListing.SALE_FIXED, fixed_price_credits=500,
            status=FounderListing.STATUS_ACTIVE,
        )

    def _task4_financial_state(self):
        from auctions.models import (
            EconomyAsset, FounderGiftClaim, FounderOwnershipLedger, WalletTransaction,
        )
        return (
            list(BidWallet.objects.order_by("pk").values_list("pk", "credits")),
            FounderOwnershipLedger.objects.count(), WalletTransaction.objects.count(),
            FounderGiftClaim.objects.count(), EconomyAsset.objects.count(),
        )

    def test_task4_historical_credit_reservations_never_transfer(self):
        from auctions.founder_cart_services import purchase_founder_vending_reservation
        for handle in ("dj", "sui", "btc"):
            with self.subTest(handle=handle):
                founder = FounderAccount.objects.create(
                    handle=handle, owner_root=self.platform,
                    status=FounderAccount.STATUS_RESERVED,
                )
                item = self._task4_item(
                    handle, purchase_mode="gift" if handle == "dj" else "self",
                    gift_recipient_email="recipient@example.com",
                )
                hold = self._task4_hold(item)
                before = self._task4_financial_state()
                for retry in range(2):
                    with self.assertRaisesMessage(FounderCartError, "Protected Founder"):
                        purchase_founder_vending_reservation(
                            purchaser=self.buyer, cart_item_id=item.pk,
                        )
                item.refresh_from_db()
                founder.refresh_from_db()
                hold.refresh_from_db()
                self.assertEqual(item.status, FounderCartItem.STATUS_QUOTED)
                self.assertEqual(hold.status, hold.STATUS_HELD)
                self.assertEqual(founder.owner_root, self.platform)
                self.assertEqual(founder.status, FounderAccount.STATUS_RESERVED)
                self.assertEqual(self._task4_financial_state(), before)

    def test_task4_cancel_releases_credit_hold_once_without_unreserving(self):
        from auctions.founder_cart_services import cancel_founder_vending_reservation
        founder = FounderAccount.objects.create(
            handle="sui", status=FounderAccount.STATUS_RESERVED,
        )
        item = self._task4_item()
        hold = self._task4_hold(item)
        before = self._task4_financial_state()
        with self.assertRaises(FounderCartError):
            cancel_founder_vending_reservation(purchaser=self.dj, cart_item_id=item.pk)
        self.assertEqual(self._task4_financial_state(), before)
        self.assertTrue(cancel_founder_vending_reservation(
            purchaser=self.buyer, cart_item_id=item.pk,
        )[1])
        self.assertFalse(cancel_founder_vending_reservation(
            purchaser=self.buyer, cart_item_id=item.pk,
        )[1])
        self.buyer.bidwallet.refresh_from_db()
        founder.refresh_from_db()
        hold.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(self.buyer.bidwallet.credits, 200000)
        self.assertEqual(founder.status, FounderAccount.STATUS_RESERVED)
        self.assertIsNone(founder.owner_root_id)
        self.assertEqual(hold.status, hold.STATUS_RELEASED)
        self.assertEqual(item.status, FounderCartItem.STATUS_CANCELLED)
        self.assertEqual(self._task4_financial_state()[1:], before[1:])

    def test_task4_expiry_preserves_paid_obligation_and_releases_eligible_hold(self):
        from auctions.founder_cart_services import (
            cancel_founder_vending_reservation, expire_founder_vending_reservations,
        )
        founder = FounderAccount.objects.create(
            handle="sui", status=FounderAccount.STATUS_RESERVED,
        )
        credit = self._task4_item()
        hold = self._task4_hold(credit)
        external = self._task4_item(method="btc")
        intent = self._task4_intent("btc", item=external)
        FounderCartItem.objects.filter(pk__in=[credit.pk, external.pk]).update(
            reservation_expires_at=timezone.now() - timedelta(minutes=1),
        )
        payment_before = type(intent).objects.filter(pk=intent.pk).values().get()
        with self.assertRaisesMessage(FounderCartError, "operator reconciliation"):
            cancel_founder_vending_reservation(purchaser=self.buyer, cart_item_id=external.pk)
        before = self._task4_financial_state()
        self.assertEqual(expire_founder_vending_reservations(), 1)
        self.assertEqual(expire_founder_vending_reservations(), 0)
        credit.refresh_from_db()
        external.refresh_from_db()
        hold.refresh_from_db()
        founder.refresh_from_db()
        self.buyer.bidwallet.refresh_from_db()
        self.assertEqual(credit.status, FounderCartItem.STATUS_EXPIRED)
        self.assertEqual(hold.status, hold.STATUS_RELEASED)
        self.assertEqual(external.status, FounderCartItem.STATUS_QUOTED)
        self.assertEqual(founder.status, FounderAccount.STATUS_RESERVED)
        self.assertEqual(self.buyer.bidwallet.credits, 200000)
        self.assertEqual(type(intent).objects.filter(pk=intent.pk).values().get(), payment_before)
        self.assertEqual(self._task4_financial_state()[1:], before[1:])

    def test_task4_settled_vending_rails_remain_unfulfilled(self):
        from auctions.payment_services import PaymentFulfillmentError, fulfill_payment_intent
        founder = FounderAccount.objects.create(
            handle="sui", owner_root=self.platform, status=FounderAccount.STATUS_RESERVED,
        )
        for method in ("btc", "doge", "sui"):
            with self.subTest(method=method):
                item = self._task4_item(method=method)
                intent = self._task4_intent(method, item=item)
                before = self._task4_financial_state()
                payment_before = type(intent).objects.filter(pk=intent.pk).values().get()
                for retry in range(2):
                    with self.assertRaisesMessage(PaymentFulfillmentError, "Protected Founder"):
                        fulfill_payment_intent(intent.pk)
                founder.refresh_from_db()
                item.refresh_from_db()
                self.assertEqual(founder.owner_root, self.platform)
                self.assertEqual(founder.status, FounderAccount.STATUS_RESERVED)
                self.assertEqual(item.status, FounderCartItem.STATUS_QUOTED)
                self.assertEqual(type(intent).objects.filter(pk=intent.pk).values().get(), payment_before)
                self.assertEqual(self._task4_financial_state(), before)

    def test_task4_vending_cannot_open_or_reprice_external_checkout(self):
        from unittest.mock import patch
        from auctions.btcpay import BTCPayError, create_payment_intent_invoice
        from auctions.founder_cart_services import create_external_founder_payment_intent
        from auctions.models import PaymentIntent
        from auctions.sui_quote_services import SuiPaymentQuoteError, freeze_founder_sui_quote
        FounderAccount.objects.create(handle="sui", status=FounderAccount.STATUS_RESERVED)
        with patch("auctions.btcpay.create_invoice") as invoice, patch(
            "auctions.sui_quote_services.quote_sui_payment"
        ) as quote:
            for method in ("btc", "doge", "sui"):
                item = self._task4_item(method=method)
                count = PaymentIntent.objects.count()
                with self.assertRaisesMessage(FounderCartError, "Protected Founder"):
                    create_external_founder_payment_intent(
                        purchaser=self.buyer, cart_item_id=item.pk,
                    )
                self.assertEqual(PaymentIntent.objects.count(), count)
                intent = self._task4_intent(method, item=item, settled=False)
                before = PaymentIntent.objects.filter(pk=intent.pk).values().get()
                with self.assertRaisesMessage(FounderCartError, "Protected Founder"):
                    create_external_founder_payment_intent(
                        purchaser=self.buyer, cart_item_id=item.pk,
                    )
                if method == "sui":
                    with self.assertRaisesMessage(SuiPaymentQuoteError, "Protected Founder"):
                        freeze_founder_sui_quote(payment_intent_id=intent.pk)
                else:
                    with self.assertRaisesMessage(BTCPayError, "Protected Founder"):
                        create_payment_intent_invoice(intent)
                self.assertEqual(PaymentIntent.objects.filter(pk=intent.pk).values().get(), before)
            invoice.assert_not_called()
            quote.assert_not_called()

    def test_task4_settled_p2p_rails_remain_unfulfilled(self):
        from auctions.payment_services import PaymentFulfillmentError, fulfill_payment_intent
        listing = self._task4_listing()
        before = self._task4_financial_state()
        for method in ("btc", "doge", "sui"):
            with self.subTest(method=method):
                intent = self._task4_intent(method, listing=listing)
                original = type(intent).objects.filter(pk=intent.pk).values().get()
                for retry in range(2):
                    with self.assertRaisesMessage(PaymentFulfillmentError, "Protected Founder"):
                        fulfill_payment_intent(intent.pk)
                self.assertEqual(type(intent).objects.filter(pk=intent.pk).values().get(), original)
        listing.refresh_from_db()
        listing.founder_account.refresh_from_db()
        self.assertEqual(listing.status, FounderListing.STATUS_ACTIVE)
        self.assertEqual(listing.founder_account.owner_root, self.platform)
        self.assertEqual(self._task4_financial_state(), before)

    def test_task4_p2p_checkout_and_quote_refresh_are_blocked(self):
        from unittest.mock import patch
        from auctions.btcpay import BTCPayError, create_payment_intent_invoice
        from auctions.models import PaymentIntent
        from auctions.p2p_payment_services import (
            P2PPaymentError, create_p2p_external_payment_intent,
            freeze_p2p_sui_quote, refresh_p2p_sui_quote,
        )
        listing = self._task4_listing()
        count = PaymentIntent.objects.count()
        for method in ("btc", "doge", "sui"):
            with self.assertRaisesMessage(P2PPaymentError, "Protected Founder"):
                create_p2p_external_payment_intent(
                    listing=listing, buyer=self.buyer, payment_method=method,
                )
        self.assertEqual(PaymentIntent.objects.count(), count)
        with patch("auctions.p2p_payment_services.quote_sui_payment") as quote, patch(
            "auctions.btcpay.create_invoice"
        ) as invoice:
            for method in ("btc", "doge", "sui"):
                intent = self._task4_intent(method, listing=listing, settled=False)
                if method == "sui":
                    intent.metadata["sui_quote_expires_at"] = (
                        timezone.now() - timedelta(minutes=1)
                    ).isoformat()
                    intent.save(update_fields=["metadata"])
                before = PaymentIntent.objects.filter(pk=intent.pk).values().get()
                if method == "sui":
                    for service in (freeze_p2p_sui_quote, refresh_p2p_sui_quote):
                        with self.assertRaisesMessage(P2PPaymentError, "Protected Founder"):
                            service(payment_intent_id=intent.pk)
                else:
                    with self.assertRaisesMessage(BTCPayError, "Protected Founder"):
                        create_payment_intent_invoice(intent)
                self.assertEqual(PaymentIntent.objects.filter(pk=intent.pk).values().get(), before)
            quote.assert_not_called()
            invoice.assert_not_called()

    def test_task4_existing_sui_payment_can_settle_but_worker_cannot_transfer(self):
        from io import StringIO
        from unittest.mock import patch
        from django.core.management import call_command
        from auctions.models import PaymentIntent
        from auctions.sui_payment_services import settle_founder_sui_payment
        from auctions.p2p_payment_services import settle_p2p_sui_payment
        listing = self._task4_listing()
        item = self._task4_item(method="sui")
        vending = self._task4_intent("sui", item=item, settled=False)
        p2p = self._task4_intent("sui", listing=listing, settled=False)
        before = self._task4_financial_state()
        recipient = "0x" + "a" * 64
        for intent, service, provider in (
            (vending, settle_founder_sui_payment, "auctions.sui_payment_services.verify_sui_payment"),
            (p2p, settle_p2p_sui_payment, "auctions.p2p_payment_services.verify_sui_payment"),
        ):
            digest = "protected-synthetic-digest-" + str(intent.pk)
            response = {"verification": {
                "network": "mainnet", "success": True, "sufficient": True,
                "tx_digest": digest, "recipient_address": recipient,
                "received_mist": "1000000000", "sender_address": "0x" + "b" * 64,
            }}
            kwargs = {"payment_intent_id": intent.pk, "tx_digest": digest}
            if intent.pk == vending.pk:
                kwargs.update(recipient_address=recipient, minimum_amount_mist=1000000000)
            with patch(provider, return_value=response) as verify:
                settled, created = service(**kwargs)
                self.assertTrue(created)
                self.assertEqual(settled.status, "settled")
                self.assertFalse(service(**kwargs)[1])
                verify.assert_called_once()
        ordinary = PaymentIntent.objects.create(
            user=self.buyer, purpose="integration_test", amount="1.00",
            status="settled", settlement_source="btcpay",
            btcpay_invoice_id="ordinary-test-fulfillment", paid_at=timezone.now(),
        )
        original = list(PaymentIntent.objects.filter(pk__in=[vending.pk, p2p.pk]).order_by("pk").values())
        output, errors = StringIO(), StringIO()
        call_command("fulfill_settled_payments", stdout=output, stderr=errors)
        self.assertEqual(
            list(PaymentIntent.objects.filter(pk__in=[vending.pk, p2p.pk]).order_by("pk").values()),
            original,
        )
        ordinary.refresh_from_db()
        self.assertEqual(ordinary.status, "fulfilled")
        self.assertIn("failed=2", output.getvalue())
        self.assertEqual(self._task4_financial_state(), before)

    def test_task4_historical_gift_claim_cannot_transfer_protected_name(self):
        from auctions.founder_gift_services import (
            FounderGiftError, claim_founder_gift, gift_token_hash,
        )
        from auctions.models import FounderGiftClaim
        founder = FounderAccount.objects.create(
            handle="sui", owner_root=self.buyer, status=FounderAccount.STATUS_OWNED,
        )
        item = self._task4_item(purchase_mode="gift", gift_recipient_email="recipient@example.com")
        item.status = FounderCartItem.STATUS_PURCHASED
        item.save(update_fields=["status"])
        self.dj.email = "recipient@example.com"
        self.dj.save(update_fields=["email"])
        token = "synthetic-test-claim"
        claim = FounderGiftClaim.objects.create(
            cart_item=item, founder_account=founder, purchaser=self.buyer,
            recipient_email=self.dj.email, token_hash=gift_token_hash(token),
            expires_at=timezone.now() + timedelta(hours=1),
        )
        before = self._task4_financial_state()
        with self.assertRaisesMessage(FounderGiftError, "Protected Founder"):
            claim_founder_gift(raw_token=token, recipient_user=self.dj)
        claim.refresh_from_db()
        founder.refresh_from_db()
        self.assertEqual(claim.status, FounderGiftClaim.STATUS_PENDING)
        self.assertIsNone(claim.claimed_by_id)
        self.assertEqual(founder.owner_root, self.buyer)
        self.assertEqual(self._task4_financial_state(), before)

    def test_task4_historical_checkout_displays_verification_not_payment(self):
        from html.parser import HTMLParser

        from django.conf import settings
        from django.urls import reverse

        class CheckoutMarkup(HTMLParser):
            def __init__(self):
                super().__init__()
                self.nodes = []
                self.current_form = None

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "form":
                    self.current_form = attrs
                self.nodes.append((tag, attrs, self.current_form))

            def handle_endtag(self, tag):
                if tag == "form":
                    self.current_form = None

        listing = self._task4_listing()
        item = self._task4_item(method="sui", checkout_origin="sui")
        vending = self._task4_intent("sui", item=item, settled=False)
        p2p = self._task4_intent("sui", listing=listing, settled=False)
        listing.status = FounderListing.STATUS_CANCELLED
        listing.save(update_fields=["status"])
        self.client.force_login(self.buyer)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        for url, payment_url in (
            (reverse("sui_coin_bakery"), reverse("buy_founder_vending", args=[item.pk])),
            (reverse("confirm_founder_p2p_purchase", args=[listing.pk]),
             reverse("buy_founder_p2p_listing", args=[listing.pk])),
        ):
            intent = vending if url == reverse("sui_coin_bakery") else p2p
            response = self.client.get(url, {"sui_payment_intent": intent.pk})
            self.assertEqual(
                response.wsgi_request.LANGUAGE_CODE.split("-")[0], "en"
            )
            self.assertContains(response, "Do not send another payment.")
            self.assertContains(response, 'name="tx_digest"')

            markup = CheckoutMarkup()
            markup.feed(response.content.decode(response.charset))

            digest_inputs = [
                (attrs, form)
                for tag, attrs, form in markup.nodes
                if tag == "input" and attrs.get("name") == "tx_digest"
            ]
            self.assertEqual(len(digest_inputs), 1)
            digest_attrs, verification_form = digest_inputs[0]
            self.assertEqual(digest_attrs.get("type", "text"), "text")
            self.assertNotIn("disabled", digest_attrs)
            self.assertNotIn("readonly", digest_attrs)
            self.assertNotIn("hidden", digest_attrs)
            self.assertIsNotNone(verification_form)
            self.assertEqual(
                verification_form.get("method", "get").lower(), "post"
            )
            self.assertTrue(any(
                tag == "button"
                and form is verification_form
                and attrs.get("type", "submit") == "submit"
                and "disabled" not in attrs
                for tag, attrs, form in markup.nodes
            ))

            self.assertNotContains(response, payment_url)
            self.assertNotContains(response, intent.metadata["sui_payment_address"])
            self.assertFalse(any(
                attrs.get("id") == "founder-sui-wallet-pay"
                for _, attrs, _ in markup.nodes
            ))
        self.client.force_login(self.dj)
        for url, intent in (
            (reverse("sui_coin_bakery"), vending),
            (reverse("confirm_founder_p2p_purchase", args=[listing.pk]), p2p),
        ):
            self.assertNotContains(
                self.client.get(url, {"sui_payment_intent": intent.pk}), 'name="tx_digest"',
            )

    def _r4_03_state(self):
        from auctions import models

        names = (
            "BidWallet",
            "WalletTransaction",
            "FounderAccount",
            "FounderListing",
            "FounderCart",
            "FounderCartItem",
            "FounderCreditHold",
            "FounderVendingHold",
            "FounderOwnershipLedger",
            "FounderGiftClaim",
            "EconomyAsset",
        )

        return {
            name: list(
                getattr(models, name).objects
                .order_by("pk").values()
            )
            for name in names
        }

    def _r4_03_payment_rows(self):
        from auctions.models import PaymentIntent

        return list(
            PaymentIntent.objects.order_by("pk").values()
        )

    def _r4_03_btcpay_intents(self, method):
        listing = self._task4_listing()
        item = self._task4_item(method=method)

        intents = [
            self._task4_intent(
                method, item=item, settled=False,
            ),
            self._task4_intent(
                method, listing=listing, settled=False,
            ),
        ]

        for channel, intent in zip(
            ("vending", "p2p"), intents,
        ):
            intent.btcpay_invoice_id = (
                f"r4-03-{channel}-{method}"
            )
            intent.status = "invoice_created"
            intent.save(update_fields=[
                "btcpay_invoice_id", "status", "updated_at",
            ])

        return intents

    def _r4_03_callback(
        self,
        intent,
        *,
        status="Settled",
        paid_rails=None,
        valid_signature=True,
        valid_store=True,
    ):
        import hashlib
        import hmac
        import json
        from unittest.mock import patch
        from django.test import override_settings
        from django.urls import reverse

        secret = "r4-03-synthetic-webhook-secret"
        store = "r4-03-synthetic-store"

        body = json.dumps({
            "storeId": store if valid_store else "wrong-store",
            "invoiceId": intent.btcpay_invoice_id,
        }).encode("utf-8")

        signature = "sha256=" + hmac.new(
            secret.encode("utf-8"),
            body,
            hashlib.sha256,
        ).hexdigest()

        if not valid_signature:
            signature = "sha256=" + "0" * 64

        if paid_rails is None:
            paid_rails = (
                intent.metadata["payment_method"].upper()
                + "-CHAIN",
            )

        methods = [
            {
                "paymentMethodId": rail,
                "payments": (
                    [{"status": "Settled", "value": "1.0"}]
                    if rail in paid_rails else []
                ),
            }
            for rail in ("BTC-CHAIN", "DOGE-CHAIN")
        ]

        with (
            override_settings(
                BTCPAY_WEBHOOK_SECRET=secret,
                BTCPAY_STORE_ID=store,
            ),
            patch(
                "auctions.btcpay._request",
                side_effect=AssertionError(
                    "Unexpected external BTCPay request"
                ),
            ) as external,
            patch(
                "auctions.btcpay.get_invoice",
                return_value={
                    "id": intent.btcpay_invoice_id,
                    "status": status,
                },
            ) as get_invoice,
            patch(
                "auctions.btcpay.get_invoice_payment_methods",
                return_value=methods,
            ) as get_methods,
        ):
            response = self.client.post(
                reverse("btcpay_webhook"),
                data=body,
                content_type="application/json",
                HTTP_BTCPAY_SIG=signature,
            )

            external.assert_not_called()

            if valid_signature and valid_store:
                get_invoice.assert_called_once_with(
                    intent.btcpay_invoice_id
                )
                if status == "Settled":
                    get_methods.assert_called_once_with(
                        intent.btcpay_invoice_id
                    )
                else:
                    get_methods.assert_not_called()
            else:
                get_invoice.assert_not_called()
                get_methods.assert_not_called()

        return response

    def _r4_03_worker_preserves(self, intents, before):
        from io import StringIO
        from django.core.management import call_command
        from auctions.models import PaymentIntent

        ids = [intent.pk for intent in intents]

        def protected_rows():
            return list(
                PaymentIntent.objects.filter(pk__in=ids)
                .order_by("pk").values()
            )

        original = protected_rows()

        ordinary = PaymentIntent.objects.create(
            user=self.buyer,
            purpose="integration_test",
            amount="1.00",
            status="settled",
            settlement_source="btcpay",
            btcpay_invoice_id="r4-03-ordinary-control",
            paid_at=timezone.now(),
        )

        count = PaymentIntent.objects.count()

        for retry in range(2):
            output, errors = StringIO(), StringIO()

            call_command(
                "fulfill_settled_payments",
                stdout=output,
                stderr=errors,
            )

            ordinary.refresh_from_db()
            self.assertEqual(ordinary.status, "fulfilled")
            self.assertEqual(protected_rows(), original)
            self.assertEqual(self._r4_03_state(), before)
            self.assertEqual(PaymentIntent.objects.count(), count)

            self.assertIn(
                f"failed={len(intents)}",
                output.getvalue(),
            )

    def _r4_03_confirmed_btcpay(self, method):
        from auctions.models import PaymentIntent

        intents = self._r4_03_btcpay_intents(method)
        before = self._r4_03_state()
        count = PaymentIntent.objects.count()

        for intent in intents:
            with self.subTest(intent=intent.pk):
                self.assertEqual(
                    self._r4_03_callback(intent).status_code,
                    200,
                )

                intent.refresh_from_db()
                self.assertEqual(intent.status, "settled")
                self.assertIsNotNone(intent.paid_at)
                self.assertIsNone(intent.fulfilled_at)

                original = PaymentIntent.objects.filter(
                    pk=intent.pk
                ).values().get()
                original.pop("updated_at", None)

                for status in ("Settled", "New", "Expired"):
                    self.assertEqual(
                        self._r4_03_callback(
                            intent, status=status,
                        ).status_code,
                        200,
                    )

                    current = PaymentIntent.objects.filter(
                        pk=intent.pk
                    ).values().get()
                    current.pop("updated_at", None)

                    self.assertEqual(current, original)

                self.assertEqual(self._r4_03_state(), before)
                self.assertEqual(
                    PaymentIntent.objects.count(), count,
                )

        self._r4_03_worker_preserves(intents, before)

    def test_r4_03_historical_btc_callback_preserves_obligation(self):
        self._r4_03_confirmed_btcpay("btc")

    def test_r4_03_historical_doge_callback_preserves_obligation(self):
        self._r4_03_confirmed_btcpay("doge")

    def test_r4_03_wrong_or_mixed_btcpay_rail_cannot_settle(self):
        intents = self._r4_03_btcpay_intents("btc")

        for intent in intents:
            before = self._r4_03_state()
            payments = self._r4_03_payment_rows()

            for rails in (
                ("DOGE-CHAIN",),
                ("BTC-CHAIN", "DOGE-CHAIN"),
                (),
            ):
                with self.subTest(
                    intent=intent.pk, rails=rails,
                ):
                    response = self._r4_03_callback(
                        intent, paid_rails=rails,
                    )
                    self.assertEqual(response.status_code, 409)
                    self.assertEqual(
                        self._r4_03_payment_rows(), payments,
                    )
                    self.assertEqual(self._r4_03_state(), before)

    def test_r4_03_invalid_callback_authentication_cannot_settle(self):
        intents = self._r4_03_btcpay_intents("doge")

        before = self._r4_03_state()
        payments = self._r4_03_payment_rows()

        for intent in intents:
            for options, expected in (
                ({"valid_signature": False}, 401),
                ({"valid_store": False}, 403),
            ):
                with self.subTest(
                    intent=intent.pk, options=options,
                ):
                    response = self._r4_03_callback(
                        intent, **options,
                    )
                    self.assertEqual(
                        response.status_code, expected,
                    )
                    self.assertEqual(
                        self._r4_03_payment_rows(), payments,
                    )
                    self.assertEqual(self._r4_03_state(), before)

    def _r4_03_sui_fixtures(self):
        from django.urls import reverse

        listing = self._task4_listing()
        item = self._task4_item(
            method="sui", checkout_origin="sui",
        )

        vending = self._task4_intent(
            "sui", item=item, settled=False,
        )
        p2p = self._task4_intent(
            "sui", listing=listing, settled=False,
        )

        listing.status = FounderListing.STATUS_CANCELLED
        listing.save(update_fields=["status"])

        return (
            (
                vending,
                reverse("verify_founder_sui_payment"),
                "auctions.sui_payment_services.verify_sui_payment",
                "1" * 32,
            ),
            (
                p2p,
                reverse(
                    "verify_founder_p2p_sui_payment",
                    args=[listing.pk],
                ),
                "auctions.p2p_payment_services.verify_sui_payment",
                "1" * 31 + "2",
            ),
        )

    def test_r4_03_historical_sui_http_verification_preserves_obligation(self):
        from unittest.mock import patch
        from auctions.models import PaymentIntent

        fixtures = self._r4_03_sui_fixtures()
        self.client.force_login(self.buyer)

        before = self._r4_03_state()
        count = PaymentIntent.objects.count()

        for intent, url, provider, digest in fixtures:
            with self.subTest(intent=intent.pk):
                proof = {"verification": {
                    "network": "mainnet",
                    "success": True,
                    "sufficient": True,
                    "tx_digest": digest,
                    "recipient_address": "0x" + "a" * 64,
                    "received_mist": "1000000000",
                    "sender_address": "0x" + "b" * 64,
                }}

                data = {
                    "payment_intent_id": intent.pk,
                    "tx_digest": digest,
                }

                with patch(provider, return_value=proof) as verify:
                    response = self.client.post(url, data)
                    self.assertEqual(response.status_code, 302)

                    intent.refresh_from_db()
                    self.assertEqual(intent.status, "settled")
                    self.assertEqual(
                        intent.settlement_reference, digest,
                    )
                    self.assertIsNotNone(intent.paid_at)
                    self.assertIsNone(intent.fulfilled_at)

                    original = PaymentIntent.objects.filter(
                        pk=intent.pk
                    ).values().get()

                    response = self.client.post(url, data)
                    self.assertEqual(response.status_code, 302)

                    verify.assert_called_once()

                    self.assertEqual(
                        PaymentIntent.objects.filter(
                            pk=intent.pk
                        ).values().get(),
                        original,
                    )

                self.assertEqual(self._r4_03_state(), before)
                self.assertEqual(
                    PaymentIntent.objects.count(), count,
                )

        self._r4_03_worker_preserves(
            [fixture[0] for fixture in fixtures],
            before,
        )

    def test_r4_03_foreign_sui_http_verification_never_contacts_provider(self):
        from unittest.mock import patch

        fixtures = self._r4_03_sui_fixtures()
        self.client.force_login(self.dj)

        before = self._r4_03_state()
        payments = self._r4_03_payment_rows()

        with (
            patch(
                "auctions.sui_payment_services.verify_sui_payment",
                side_effect=AssertionError("Foreign vending request"),
            ) as vending_verify,
            patch(
                "auctions.p2p_payment_services.verify_sui_payment",
                side_effect=AssertionError("Foreign P2P request"),
            ) as p2p_verify,
        ):
            for intent, url, provider, digest in fixtures:
                response = self.client.post(url, {
                    "payment_intent_id": intent.pk,
                    "tx_digest": digest,
                })

                self.assertEqual(response.status_code, 302)
                self.assertEqual(
                    self._r4_03_payment_rows(), payments,
                )
                self.assertEqual(self._r4_03_state(), before)

            vending_verify.assert_not_called()
            p2p_verify.assert_not_called()

    def test_btc_cannot_be_listed_p2p(self):
        founder = FounderAccount.objects.create(
            handle="btc",
            owner_root=self.dj,
            current_account=self.dj,
            status=FounderAccount.STATUS_OWNED,
        )

        with self.assertRaises(ValidationError):
            create_founder_listing(
                founder_account=founder,
                seller=self.dj,
                sale_type=FounderListing.SALE_FIXED,
                fixed_price_credits=100_000,
            )

        self.assertFalse(
            FounderListing.objects.filter(
                founder_account=founder,
                status=FounderListing.STATUS_ACTIVE,
            ).exists()
        )


    def test_btc_cannot_transfer_ownership(self):
        founder = FounderAccount.objects.create(
            handle="btc",
            owner_root=self.dj,
            current_account=self.dj,
            status=FounderAccount.STATUS_OWNED,
        )

        with self.assertRaises(ValidationError):
            transfer_founder_ownership(
                founder_account=founder,
                buyer=self.buyer,
                sale_price_credits=1_000,
            )

        founder.refresh_from_db()

        self.assertEqual(
            founder.owner_root_id,
            self.dj.pk,
        )


    def test_stale_btc_tienda_listing_cannot_be_purchased(self):
        founder = FounderAccount.objects.create(
            handle="btc",
            owner_root=self.platform,
            status=FounderAccount.STATUS_LISTED,
        )

        listing = FounderListing.objects.create(
            founder_account=founder,
            seller_root=self.platform,
            listing_source=FounderListing.SOURCE_TIENDA,
            tienda_lane=FounderListing.TIENDA_FIXED,
            sale_type=FounderListing.SALE_FIXED,
            fixed_price_credits=100_000,
            status=FounderListing.STATUS_ACTIVE,
        )

        before = self.buyer.bidwallet.credits

        with self.assertRaises(ValidationError):
            purchase_tienda_fixed_listing(
                listing=listing,
                buyer=self.buyer,
            )

        founder.refresh_from_db()
        listing.refresh_from_db()
        self.buyer.bidwallet.refresh_from_db()

        self.assertEqual(
            founder.owner_root_id,
            self.platform.pk,
        )
        self.assertEqual(
            listing.status,
            FounderListing.STATUS_ACTIVE,
        )
        self.assertEqual(
            self.buyer.bidwallet.credits,
            before,
        )


    def test_btc_protected_and_removed_from_curated_inventory(self):
        from auctions.management.commands.replenish_founder_tienda import (
            BLIND_HANDLES,
            BLIND_RESERVE_HANDLES,
        )

        self.assertIn("btc", PROTECTED_FOUNDER_HANDLES)
        self.assertIn("dj", PROTECTED_FOUNDER_HANDLES)
        self.assertNotIn("btc", BLIND_HANDLES + BLIND_RESERVE_HANDLES)
        self.assertTrue(is_protected_founder(FounderAccount(handle="BTC")))


    def test_btc_stale_blind_listing_rejects_new_bid_without_charge(self):
        founder = FounderAccount.objects.create(
            handle="btc",
            owner_root=self.platform,
            status=FounderAccount.STATUS_LISTED,
        )
        listing = FounderListing.objects.create(
            founder_account=founder,
            seller_root=self.platform,
            listing_source=FounderListing.SOURCE_TIENDA,
            tienda_lane=FounderListing.TIENDA_BLIND,
            sale_type=FounderListing.SALE_BLIND,
            minimum_bid_credits=500,
            starts_at=timezone.now() - timedelta(hours=1),
            ends_at=timezone.now() + timedelta(hours=1),
        )
        before = self.buyer.bidwallet.credits
        with self.assertRaises(ValidationError):
            place_founder_blind_bid(
                listing=listing,
                bidder=self.buyer,
                amount_credits=500,
            )
        self.buyer.bidwallet.refresh_from_db()
        self.assertEqual(self.buyer.bidwallet.credits, before)
        self.assertFalse(FounderBid.objects.filter(listing=listing).exists())
        self.assertFalse(FounderCreditHold.objects.filter(bid__listing=listing).exists())


    def test_btc_new_vending_reservation_or_cart_item_rejected(self):
        before = self.buyer.bidwallet.credits
        for handle in ("btc", "@BTC"):
            for service in (add_founder_cart_item, create_founder_vending_reservation):
                with self.subTest(handle=handle, service=service.__name__):
                    with self.assertRaises(FounderCartError):
                        service(purchaser=self.buyer, wanted_handle=handle,
                                budget_credits=10000)
        self.buyer.bidwallet.refresh_from_db()
        self.assertEqual(self.buyer.bidwallet.credits, before)
        self.assertFalse(FounderCartItem.objects.filter(wanted_handle="btc").exists())


    def test_funded_stale_btc_listing_requires_operator_resolution(self):
        founder = FounderAccount.objects.create(
            handle="btc",
            owner_root=self.platform,
            status=FounderAccount.STATUS_LISTED,
        )
        listing = FounderListing.objects.create(
            founder_account=founder,
            seller_root=self.platform,
            listing_source=FounderListing.SOURCE_TIENDA,
            tienda_lane=FounderListing.TIENDA_BLIND,
            sale_type=FounderListing.SALE_BLIND,
            minimum_bid_credits=500,
            starts_at=timezone.now() - timedelta(hours=2),
            ends_at=timezone.now() - timedelta(hours=1),
        )
        bid = FounderBid.objects.create(
            listing=listing,
            bidder_root=self.buyer,
            amount_credits=500,
            status=FounderBid.STATUS_ACTIVE,
        )
        wallet = self.buyer.bidwallet
        wallet.credits -= 500
        wallet.save(update_fields=["credits"])
        hold = FounderCreditHold.objects.create(
            bid=bid,
            wallet=wallet,
            amount_credits=500,
            status=FounderCreditHold.STATUS_HELD,
        )
        before = wallet.credits
        with self.assertRaises(ValidationError):
            close_founder_blind_listing(listing=listing)
        founder.refresh_from_db()
        listing.refresh_from_db()
        bid.refresh_from_db()
        hold.refresh_from_db()
        wallet.refresh_from_db()
        self.assertEqual(founder.owner_root, self.platform)
        self.assertEqual(listing.status, FounderListing.STATUS_ACTIVE)
        self.assertEqual(bid.status, FounderBid.STATUS_ACTIVE)
        self.assertEqual(hold.status, FounderCreditHold.STATUS_HELD)
        self.assertEqual(wallet.credits, before)



    def test_btc_never_eligible_for_automatic_replenishment(self):
        from auctions.founder_blind_replenishment import _eligible_asset

        founder = FounderAccount.objects.create(
            handle="btc",
            owner_root=self.platform,
            status=FounderAccount.STATUS_AVAILABLE,
        )

        for status in (
            FounderAccount.STATUS_AVAILABLE,
            FounderAccount.STATUS_TREASURY,
            FounderAccount.STATUS_RESERVED,
        ):
            with self.subTest(status=status):
                founder.status = status
                founder.save(update_fields=["status"])

                self.assertFalse(
                    _eligible_asset(
                        founder,
                        self.platform.pk,
                        timezone.now(),
                    )
                )

        self.assertFalse(
            FounderListing.objects.filter(
                founder_account=founder
            ).exists()
        )

