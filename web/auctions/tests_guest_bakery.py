from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from auctions.models import FounderAccount, FounderListing


class GuestBakeryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="bakery_test_owner")
        cls.founder = FounderAccount.objects.create(
            handle="xo",
            owner_root=cls.owner,
            status=FounderAccount.STATUS_LISTED,
            floor_price_credits=200,
        )
        cls.listing = FounderListing.objects.create(
            founder_account=cls.founder,
            seller_root=cls.owner,
            listing_source=FounderListing.SOURCE_TIENDA,
            tienda_lane=FounderListing.TIENDA_FIXED,
            sale_type=FounderListing.SALE_FIXED,
            fixed_price_credits=100000,
            status=FounderListing.STATUS_ACTIVE,
        )

    def test_guest_inventory_all_languages(self):
        for lang in ("en", "es", "pt"):
            with self.subTest(lang=lang):
                response = self.client.get(reverse("founder_tienda"), {"lang": lang}, HTTP_ACCEPT_LANGUAGE=lang)
                self.assertContains(response, "FANZ Tienda")
                self.assertContains(response, "@xo")
                self.assertTemplateUsed(response, "auctions/founder_tienda_guest.html")
                self.assertEqual([row.pk for row in response.context["fixed_listings"]], [self.listing.pk])
                self.assertEqual(response.context["fixed_listings"][0].fixed_price_credits, 100000)
                self.assertNotContains(response, 'action="' + reverse("quote_founder_vending") + '"')
                self.assertNotContains(response, self.owner.username)

    def test_guest_bakery_search_destination(self):
        for query in ("tienda", "bakery", "fanz bakery"):
            with self.subTest(query=query):
                response = self.client.get(reverse("fanz_search"), {"q": query})
                self.assertEqual(response.status_code, 200)
                rows = response.context["search_groups"]["destinations"]
                self.assertTrue(any(row["id"] == "founder_tienda" and row["url"] == reverse("founder_tienda") for row in rows))

    def test_guest_ignores_personal_checkout_parameters_and_session(self):
        session = self.client.session
        session["founder_coin_rebrand"] = {"marker": "private-rebrand-marker"}
        session.save()
        response = self.client.get(reverse("founder_tienda"), {
            "vending_item": "not-an-id",
            "sui_payment_intent": "not-an-id",
        })
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "private-rebrand-marker")
        for key in ("vending_item", "sui_checkout", "rebrand_sui_checkout", "bakery_assets", "bakery_rebrand"):
            with self.subTest(key=key):
                with self.assertRaises(KeyError):
                    response.context[key]

    def test_legacy_rebrand_url_redirects_without_revealing_checkout(self):
        session = self.client.session
        session["founder_coin_rebrand"] = {"marker": "private-rebrand-marker"}
        session.save()
        response = self.client.get(
            reverse("founder_tienda"), {"rebrand_sui_payment_intent": "not-an-id"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            reverse("sui_coin_bakery") + "?rebrand_sui_payment_intent=not-an-id#coin-rebrands",
        )
        response = self.client.get(response["Location"].split("#")[0])
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "private-rebrand-marker")
        self.assertNotContains(response, 'name="sui_recipient_address"')
        for key in ("vending_item", "sui_checkout", "bakery_assets", "bakery_rebrand"):
            with self.assertRaises(KeyError):
                response.context[key]

    def test_guest_coin_bakery_is_read_only(self):
        self.assertEqual(self.client.post(reverse("sui_coin_bakery")).status_code, 405)

    def test_guest_storefront_is_read_only(self):
        response = self.client.post(reverse("founder_tienda"))
        self.assertEqual(response.status_code, 405)

    def test_purchase_and_reservation_still_require_login(self):
        response = self.client.get(reverse("confirm_founder_tienda_purchase", args=[self.listing.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])
        response = self.client.post(reverse("quote_founder_vending"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])

    def test_member_keeps_existing_storefront(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("founder_tienda"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "auctions/founder_tienda.html")
        self.assertTemplateNotUsed(response, "auctions/founder_tienda_guest.html")
        self.assertContains(response, "@xo")
