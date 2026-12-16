from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from businesses.forms import BusinessListingForm


class WebsiteURLTests(SimpleTestCase):

    def test_https_normalization(self):
        field = BusinessListingForm().fields["website_url"]

        cases = {
            "fanz.to/dj": "https://fanz.to/dj",
            "www.example.com": "https://www.example.com",
            "https://example.com": "https://example.com",
            "http://example.com": "http://example.com",
            "": "",
        }

        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(field.clean(value), expected)

    def test_invalid_urls_rejected(self):
        field = BusinessListingForm().fields["website_url"]

        for value in [
            "not a url",
            "javascript:alert(1)",
            "ftp://example.com",
        ]:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    field.clean(value)

    def test_create_edit_and_community_forms(self):
        for kwargs in [
            {},
            {"is_edit": True},
            {"is_community_claim": True},
        ]:
            with self.subTest(kwargs=kwargs):
                field = BusinessListingForm(**kwargs).fields["website_url"]
                self.assertEqual(field.widget.input_type, "text")
                self.assertEqual(
                    field.clean("fanz.to/dj"),
                    "https://fanz.to/dj",
                )
