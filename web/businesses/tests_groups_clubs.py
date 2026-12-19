from django.test import SimpleTestCase, TestCase
from django.utils.translation import override

from businesses.category_normalizer import normalize_category
from businesses.forms import (
    BusinessListingAdminForm,
    BusinessListingForm,
)
from businesses.models import BusinessListing


class GroupsClubsChoiceTests(SimpleTestCase):

    def test_existing_industry_choices_are_preserved(self):
        self.assertEqual(
            [value for value, _ in BusinessListing.INDUSTRY_CHOICES],
            [
                "real_estate",
                "restaurant",
                "law_firm",
                "digital_business",
                "consultant",
                "transportation",
                "retail",
                "services",
                "groups_clubs",
            ],
        )

    def test_industry_field_length_is_unchanged(self):
        field = BusinessListing._meta.get_field("industry")
        self.assertEqual(field.max_length, 50)

    def test_localized_industry_labels(self):
        for language, expected in (
            ("en", "Groups/Clubs"),
            ("es", "Grupos/Clubes"),
            ("pt", "Grupos/Clubes"),
        ):
            with self.subTest(language=language):
                with override(language):
                    listing = BusinessListing(
                        industry="groups_clubs"
                    )

                    self.assertEqual(
                        listing.get_industry_display(),
                        expected,
                    )

                    choices = dict(
                        BusinessListingForm()
                        .fields["industry"].choices
                    )

                    self.assertEqual(
                        str(choices["groups_clubs"]),
                        expected,
                    )

    def test_admin_form_inherits_new_choice(self):
        choices = dict(
            BusinessListingAdminForm()
            .fields["industry"].choices
        )

        self.assertIn("groups_clubs", choices)

    def test_multilingual_category_aliases(self):
        for value in (
            "Groups/Clubs",
            "GROUPS/CLUBS",
            "  Groups/Clubs  ",
            "Grupos/Clubes",
            "Clube",
            "Clubes",
            "groups_clubs",
            "group",
            "groups",
            "club",
            "clubs",
            "group/club",
            "grupo",
            "grupos",
            "grupo/club",
            "grupo/clube",
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    normalize_category(value),
                    "groups_clubs",
                )

    def test_existing_normalization_is_preserved(self):
        for value, expected in (
            ("restaurant", "restaurant"),
            ("restaurante", "restaurant"),
            ("imobiliária", "real_estate"),
            ("law firm", "law_firm"),
            ("unknown-unmapped-category", None),
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    normalize_category(value),
                    expected,
                )


class GroupsClubsPersistenceTests(TestCase):

    def test_new_business_form_persists_groups_clubs(self):
        form = BusinessListingForm(
            data={
                "name": "WP049 Synthetic Test Club",
                "listing_origin": "own",
                "industry": "groups_clubs",
                "description": "Synthetic regression fixture",
                "tos_accepted": True,
            }
        )

        self.assertTrue(form.is_valid(), form.errors)

        listing = form.save()
        listing.refresh_from_db()

        self.assertEqual(listing.industry, "groups_clubs")

    def test_existing_business_can_change_industry(self):
        listing = BusinessListing.objects.create(
            name="WP049 Existing Synthetic Business",
            industry="services",
            description="Preserve this description",
        )

        form = BusinessListingForm(
            instance=listing,
            is_edit=True,
            data={
                "name": listing.name,
                "industry": "groups_clubs",
                "description": listing.description,
            },
        )

        self.assertTrue(form.is_valid(), form.errors)

        saved = form.save()
        saved.refresh_from_db()

        self.assertEqual(saved.pk, listing.pk)
        self.assertEqual(saved.industry, "groups_clubs")
        self.assertEqual(
            saved.description,
            "Preserve this description",
        )

    def test_unknown_industry_remains_invalid(self):
        form = BusinessListingForm(
            data={
                "name": "WP049 Invalid Industry Fixture",
                "industry": "invalid_industry",
                "tos_accepted": True,
            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn("industry", form.errors)


class GroupsClubsIntegrationTests(TestCase):

    def test_direct_import_validation(self):
        from businesses.import_services import (
            BusinessImportRecord,
            normalize_business_record,
        )

        record = BusinessImportRecord(
            name="Synthetic Groups Club",
            industry="groups_clubs",
            source_name="wp049-test",
            source_external_id="wp049-001",
        )

        normalized = normalize_business_record(record)

        self.assertEqual(
            normalized.industry,
            "groups_clubs",
        )

    def test_no_implicit_discovery_hub(self):
        from businesses.import_services import (
            BusinessImportValidationError,
            resolve_discovery_hub,
        )

        with self.assertRaisesMessage(
            BusinessImportValidationError,
            "no Discovery Hub mapping configured",
        ):
            resolve_discovery_hub("groups_clubs")

    def test_explicit_discovery_hub_is_supported(self):
        from businesses.tests import (
            create_standard_discovery_hubs,
        )
        from businesses.import_services import (
            resolve_discovery_hub,
        )

        hubs = create_standard_discovery_hubs()

        result = resolve_discovery_hub(
            "groups_clubs",
            explicit_slug="services",
        )

        self.assertEqual(result, hubs["services"])

    def test_csv_category_import_with_explicit_hub(self):
        import csv
        import tempfile
        from pathlib import Path

        from django.core.management import call_command

        from businesses.tests import (
            create_standard_discovery_hubs,
        )

        hubs = create_standard_discovery_hubs()

        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "groups-clubs.csv"

            with csv_path.open(
                "w",
                encoding="utf-8",
                newline="",
            ) as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=[
                        "name",
                        "category",
                        "source_external_id",
                        "discovery_hub_slug",
                    ],
                )

                writer.writeheader()
                writer.writerow({
                    "name": "Synthetic CSV Club",
                    "category": "Grupos/Clubes",
                    "source_external_id": "wp049-csv-001",
                    "discovery_hub_slug": "services",
                })

            call_command(
                "import_businesses_csv",
                str(csv_path),
                source_name="wp049-csv-test",
            )

        listing = BusinessListing.objects.get(
            source_external_id="wp049-csv-001",
        )

        self.assertEqual(listing.industry, "groups_clubs")
        self.assertEqual(listing.discovery_hub, hubs["services"])

    def test_global_search_preserves_new_industry(self):
        from auctions.fanz_search import search_fanz

        listing = BusinessListing.objects.create(
            name="WP049UniqueSyntheticClub",
            industry="groups_clubs",
            is_active=True,
        )

        result = search_fanz(
            listing.name,
            language="en",
        )

        matches = [
            item for item in result["results"]
            if item.get("type") == "business"
            and item.get("id") == listing.pk
        ]

        self.assertEqual(len(matches), 1)

        self.assertEqual(
            matches[0]["industry"],
            "groups_clubs",
        )

    def test_authenticated_create_and_edit_workflow(self):
        from django.contrib.auth import get_user_model
        from django.urls import reverse

        user = get_user_model().objects.create_user(
            username="wp049synthetic",
            password="synthetic-test-only",
        )

        self.client.force_login(user)

        response = self.client.post(
            reverse("businesses:create"),
            {
                "name": "WP049 HTTP Test Club",
                "listing_origin": "own",
                "industry": "groups_clubs",
                "description": "Original description",
                "tos_accepted": True,
            },
        )

        self.assertEqual(response.status_code, 302)

        listing = BusinessListing.objects.get(
            owner=user,
            name="WP049 HTTP Test Club",
        )

        self.assertEqual(listing.industry, "groups_clubs")
        self.assertTrue(listing.is_claimed)

        listing.industry = "services"
        listing.save(update_fields=["industry"])

        response = self.client.post(
            reverse(
                "businesses:edit",
                kwargs={"slug": listing.slug},
            ),
            {
                "name": listing.name,
                "industry": "groups_clubs",
                "description": listing.description,
            },
        )

        self.assertEqual(response.status_code, 302)

        listing.refresh_from_db()

        self.assertEqual(listing.industry, "groups_clubs")
        self.assertEqual(listing.owner, user)
        self.assertEqual(
            listing.description,
            "Original description",
        )
