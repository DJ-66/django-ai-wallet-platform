from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.test import TransactionTestCase
from django.urls import reverse

from .fanz_search import _search_destinations


class BakerySearchBrandingTests(SimpleTestCase):

    def test_existing_storefront_route_preserved(self):
        self.assertEqual(
            reverse("founder_tienda"),
            "/auctions/founder/tienda/",
        )

    def test_new_and_legacy_search_aliases(self):
        queries = (
            "fanz bakery",
            "bakery",
            "find your name",
            "find your @name",
            "founder tienda",
            "founder store",
            "founder shop",
            "tienda",
            "loja founder",
            "mercado founder",
        )

        for query in queries:
            with self.subTest(query=query):
                results = _search_destinations(
                    query,
                    limit=10,
                )

                matches = [
                    result for result in results
                    if result["url"] == reverse("founder_tienda")
                ]

                self.assertEqual(len(matches), 1)
                self.assertEqual(
                    matches[0]["title"],
                    "FANZ Tienda",
                )


class BakeryStorefrontBrandingTests(TestCase):

    def setUp(self):
        self.viewer = get_user_model().objects.create_user(
            username="bakery_branding_viewer",
            password="test-password",
        )
        self.client.force_login(self.viewer)

    def test_storefront_branding_all_languages(self):
        for lang in ("en", "es", "pt"):
            with self.subTest(language=lang):
                response = self.client.get(
                    reverse("founder_tienda"),
                    {"lang": lang},
                    HTTP_ACCEPT_LANGUAGE=lang,
                )

                self.assertEqual(response.status_code, 200)

                self.assertContains(response, "<h1>FANZ Tienda</h1>", count=1)
                self.assertNotContains(response, 'name="sui_recipient_address"')
                self.assertNotContains(response, 'id="bakery-asset"')
                self.assertNotContains(response, 'href="#coin-rebrands"')
                self.assertContains(response, reverse("sui_coin_bakery") + "#coin-rebrands")

                coin_page = self.client.get(
                    reverse("sui_coin_bakery"),
                    {"lang": lang},
                    HTTP_ACCEPT_LANGUAGE=lang,
                )
                self.assertContains(coin_page, 'name="sui_recipient_address"')
                self.assertContains(coin_page, 'id="coin-rebrands"')
                self.assertContains(coin_page, 'id="vending-mode"')
                self.assertContains(coin_page, 'name="checkout_surface" value="sui"')

    def test_official_sui_profile_links_to_bakery_without_replacing_profile(self):
        from .models import UserProfile

        User = get_user_model()
        account = User.objects.filter(username__iexact="sui").first()
        if account is None:
            account = User.objects.create_user(username="sui")
        profile, _ = UserProfile.objects.get_or_create(user=account)
        profile.is_platform_account = True
        profile.save(update_fields=["is_platform_account"])
        for lang, copy in (
            ("en", "payouts are not yet enabled"),
            ("es", "aún no están habilitados"),
            ("pt", "ainda não estão habilitados"),
        ):
            with self.subTest(language=lang):
                response = self.client.get(
                    reverse("public_profile_root", kwargs={"username": account.username}),
                    {"lang": lang},
                )
                self.assertTemplateUsed(response, "auctions/public_profile.html")
                self.assertContains(response, 'id="coin-rebrands"')
                self.assertContains(response, 'id="vending-mode"')
                self.assertNotContains(response, "FANZ Node Runner (FNR)")
                ai, _ = User.objects.get_or_create(username="ai")
                ai_profile, _ = UserProfile.objects.get_or_create(user=ai)
                ai_profile.is_platform_account = True
                ai_profile.save(update_fields=["is_platform_account"])
                dashboard = self.client.get(reverse("ai_home"), {"lang": lang})
                self.assertContains(dashboard, "FANZ Node Runner (FNR)")
                self.assertContains(dashboard, "50/50")
                self.assertContains(dashboard, copy)
                self.assertContains(dashboard, "/sui/#coin-rebrands")

    def test_coin_intent_routes_to_sui_bakery(self):
        for query in ("coin bakery", "coin rebrands", "sui coin bakery"):
            with self.subTest(query=query):
                results = _search_destinations(query, limit=10)
                self.assertEqual(results[0]["url"], reverse("sui_coin_bakery"))
                self.assertEqual(results[0]["id"], "sui_coin_bakery")


class BakeryMarketingPresentationTests(SimpleTestCase):
    """WP04.5: localized marketing and price availability."""

    EXPECTED = {'en': ('Premium 1-4 Char @names.',
            'Income-Producing Digital Properties...',
            'As Low As 200 FANZ Credits.',
            'Buy It. Promote It. Re-Sell It. $$$!',
            '— Deeded Virtual Assets —'),
     'es': ('@Nombres Premium de 1 a 4 caracteres.',
            'Propiedades digitales generadoras de ingresos...',
            'Desde solo 200 Créditos FANZ.',
            '¡Compra. Promociona. Revende. $$$!',
            '— Activos Virtuales con Título de Propiedad —'),
     'pt': ('@Nomes Premium de 1 a 4 caracteres.',
            'Propriedades digitais geradoras de renda...',
            'A partir de apenas 200 Créditos FANZ.',
            'Compre. Promova. Revenda. $$$!',
            '— Ativos Virtuais com Título de Propriedade —')}

    def render_marketing(self, language, available):
        from django.template import Context, Template
        from django.template.loader import get_template
        from django.utils.translation import override

        source = get_template(
            "auctions/founder_tienda.html"
        ).template.source

        start = source.index(
            '<div class="founder-marketing">'
        )

        end = source.index("</div>", start) + len("</div>")

        fragment = source[start:end]

        with override(language):
            return Template(
                "{% load i18n %}" + fragment
            ).render(
                Context({
                    "wasteland_listings": (
                        [object()] if available else []
                    ),
                })
            )

    def test_marketing_copy_all_languages_with_inventory(self):
        for language, expected in self.EXPECTED.items():
            with self.subTest(language=language):
                rendered = self.render_marketing(
                    language,
                    available=True,
                )

                for message in expected:
                    self.assertEqual(
                        rendered.count(message),
                        1,
                        message,
                    )

                positions = [
                    rendered.index(message)
                    for message in expected
                ]

                self.assertEqual(
                    positions,
                    sorted(positions),
                )

    def test_price_hidden_when_wasteland_is_sold_out(self):
        for language, expected in self.EXPECTED.items():
            with self.subTest(language=language):
                rendered = self.render_marketing(
                    language,
                    available=False,
                )

                self.assertNotIn(
                    expected[2],
                    rendered,
                )

                self.assertNotIn(
                    'class="founder-marketing-price"',
                    rendered,
                )

                for index in (0, 1, 3, 4):
                    self.assertEqual(
                        rendered.count(expected[index]),
                        1,
                    )

    def test_marketing_styles_remain_scoped(self):
        from django.template.loader import get_template

        source = get_template(
            "auctions/includes/_founder_bakery_styles.html"
        ).template.source

        for suffix in (
            "premium",
            "properties",
            "price",
            "action",
            "deed",
        ):
            with self.subTest(style=suffix):
                self.assertIn(
                    ".founder-hero .founder-marketing-"
                    + suffix + " {",
                    source,
                )


class CoinRebrandReceiptCommitTests(TransactionTestCase):
    def test_r5_04_outer_commit_failure_preserves_original_entitlement(self):
        from unittest.mock import patch
        from django.db import DatabaseError, connections
        from .coin_rebrand_services import (
            PENDING_REBRAND_KEY,
            VERIFIED_REBRAND_KEY,
            reconcile_pending_coin_image,
        )
        from .models import EconomyAsset, PaymentIntent
        from .tests import CoinRebrandHTTPFlowTests as flow

        # Reuse the already-qualified synthetic fixture, not its test suite.
        flow.setUp(self)

        intent = flow._historical_rebrand(self, "btc", "fulfilled")

        with patch(
            "auctions.sui_adapter.verify_creator_coin_image_rebrand",
            side_effect=AssertionError("Unexpected verification during preparation"),
        ):
            digest = flow._prepare_bound_image(self, intent)

        before = flow._r5_04_receipt_state(self)
        pending = before["asset"]["metadata"][PENDING_REBRAND_KEY]
        key = pending["publication_key"]
        icon = pending["icon_url"]

        connection = connections["default"]

        # This must be an outer transaction, not a TestCase savepoint.
        self.assertTrue(connection.get_autocommit())
        self.assertFalse(connection.in_atomic_block)

        def fail_commit():
            self.assertFalse(connection.get_autocommit())

            payment = PaymentIntent.objects.get(pk=intent.pk)
            asset = EconomyAsset.objects.get(pk=self.asset.pk)
            receipt = payment.metadata[VERIFIED_REBRAND_KEY]

            self.assertEqual(asset.metadata[VERIFIED_REBRAND_KEY], receipt)
            self.assertNotIn(PENDING_REBRAND_KEY, asset.metadata)
            self.assertEqual(receipt["tx_digest"], digest)
            self.assertEqual(receipt["payment_intent_id"], intent.pk)

            flow._r5_04_assert_recovered_state(
                self, before, intent, digest, receipt
            )

            status.assert_called_once_with(key)

            # Fail before the actual database commit.
            raise DatabaseError("Synthetic R5-04 outer commit failure")

        with patch(
            "auctions.sui_adapter.get_creator_coin_image_status",
            return_value=flow._r4_02_journal(self, digest, icon),
        ) as status, patch(
            "auctions.sui_adapter.prepare_creator_coin_image_rebrand",
            side_effect=AssertionError("Replacement transaction forbidden"),
        ) as prepare, patch(
            "auctions.sui_adapter.verify_creator_coin_image_rebrand",
            side_effect=AssertionError("Confirmed journal is sufficient"),
        ) as verify:

            with patch.object(
                connection, "commit", side_effect=fail_commit
            ) as commit, patch.object(
                connection, "rollback", wraps=connection.rollback
            ) as rollback:

                with self.assertRaisesMessage(
                    DatabaseError, "Synthetic R5-04 outer commit failure"
                ):
                    reconcile_pending_coin_image(
                        user=self.owner,
                        asset_id=self.asset.pk,
                        tx_digest=digest,
                    )

                commit.assert_called_once_with()
                rollback.assert_called_once_with()

            self.assertTrue(connection.get_autocommit())
            self.assertFalse(connection.in_atomic_block)

            # Both receipt writes must have rolled back.
            self.assertEqual(flow._r5_04_receipt_state(self), before)

            # The original preparation can be reconciled and committed.
            asset, receipt = reconcile_pending_coin_image(
                user=self.owner,
                asset_id=self.asset.pk,
                tx_digest=digest,
            )

            self.assertEqual(asset.pk, self.asset.pk)

            flow._r5_04_assert_recovered_state(
                self, before, intent, digest, receipt
            )

            recovered = flow._r5_04_receipt_state(self)

            _, retry = reconcile_pending_coin_image(
                user=self.owner,
                asset_id=self.asset.pk,
                tx_digest=digest,
            )

            self.assertEqual(retry, receipt)
            self.assertEqual(flow._r5_04_receipt_state(self), recovered)
            self.assertEqual(status.call_count, 2)
            self.assertEqual(
                [call.args for call in status.call_args_list],
                [(key,), (key,)],
            )

            prepare.assert_not_called()
            verify.assert_not_called()
