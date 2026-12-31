import re
from pathlib import Path

from django.core.exceptions import ValidationError
from django.template import Context, Template
from django.test import SimpleTestCase

from .forms import UserProfileForm
from .models import UserProfile
from .profile_whatsapp import whatsapp_profile_url


GROUP = "https://chat.whatsapp.com/ABCDEFGHIJKLMNOPQRSTUV"
DIRECT = "https://wa.me/12025550123"
PHONE = "12025550123"


class WhatsAppProfileTests(SimpleTestCase):

    def test_model_capacity(self):
        field = UserProfile._meta.get_field("whatsapp")
        self.assertEqual(field.max_length, 255)
        self.assertTrue(field.blank)

    def test_form_capacity(self):
        form = UserProfileForm()
        field = form.fields["whatsapp"]

        self.assertEqual(field.max_length, 255)
        self.assertEqual(field.widget.attrs["maxlength"], "255")
        self.assertEqual(field.clean(GROUP), GROUP)

    def test_group_invite_preserved(self):
        self.assertGreater(len(GROUP), 40)
        self.assertEqual(whatsapp_profile_url(GROUP), GROUP)

    def test_direct_url_preserved(self):
        self.assertEqual(whatsapp_profile_url(DIRECT), DIRECT)

    def test_direct_url_query_preserved(self):
        url = DIRECT + "?text=Hello%20FANZ"
        self.assertEqual(whatsapp_profile_url(url), url)

    def test_group_query_preserved(self):
        url = GROUP + "?mode=example"
        self.assertEqual(whatsapp_profile_url(url), url)

    def test_original_phone_preserved(self):
        self.assertEqual(whatsapp_profile_url(PHONE), DIRECT)

    def test_formatted_phone_supported(self):
        self.assertEqual(
            whatsapp_profile_url("+1 (202) 555-0123"),
            DIRECT,
        )

    def test_trailing_whitespace_removed(self):
        self.assertEqual(
            whatsapp_profile_url(GROUP + "\u00a0"),
            GROUP,
        )

    def test_empty_value(self):
        self.assertEqual(whatsapp_profile_url(""), "")

    def test_unapproved_urls_denied(self):
        values = [
            "javascript:alert(1)",
            "http://wa.me/12025550123",
            "https://example.com/group",
            "https://wa.me.example.com/12025550123",
            "https://chat.whatsapp.com.example.com/ABCDE",
            "https://wa.me@evil.test/12025550123",
            "https://wa.me:444/12025550123",
            "https://wa.me/../12025550123",
            "https://wa.me/%2f%2fevil.test",
            "https://wa.me/not-a-number",
            "https://wa.me/12025550123#fragment",
            "https://wa.me\\@evil.test/12025550123",
            "https://wa.me/\n12025550123",
        ]

        for value in values:
            with self.subTest(value=value):
                self.assertEqual(whatsapp_profile_url(value), "")

    def test_oversized_value_denied(self):
        value = GROUP + "A" * 255
        self.assertEqual(whatsapp_profile_url(value), "")

    def test_valid_form_cleaning(self):
        form = UserProfileForm()
        form.cleaned_data = {"whatsapp": GROUP}

        self.assertEqual(form.clean_whatsapp(), GROUP)

    def test_invalid_form_cleaning(self):
        form = UserProfileForm()
        form.cleaned_data = {"whatsapp": "https://evil.test/"}

        with self.assertRaises(ValidationError):
            form.clean_whatsapp()

    def test_unchanged_legacy_value_preserved(self):
        profile = UserProfile(
            pk=123,
            whatsapp="legacy-invalid-value",
        )

        form = UserProfileForm(instance=profile)
        form.cleaned_data = {"whatsapp": profile.whatsapp}

        self.assertEqual(
            form.clean_whatsapp(),
            "legacy-invalid-value",
        )
        self.assertEqual(profile.whatsapp_url, "")

    def test_public_template_link_rendering(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "templates/auctions/public_profile.html"
        ).read_text(encoding="utf-8")

        match = re.search(
            r"{% if profile\.whatsapp_url %}.*?{% endif %}",
            source,
            re.S,
        )

        self.assertIsNotNone(match)
        template = Template(match.group(0))

        for value, expected in (
            (GROUP, GROUP),
            (DIRECT, DIRECT),
            (PHONE, DIRECT),
        ):
            with self.subTest(value=value):
                html = template.render(Context({
                    "profile": UserProfile(whatsapp=value)
                }))

                self.assertIn(f'href="{expected}"', html)
                self.assertNotIn("wa.me/https://", html)

        html = template.render(Context({
            "profile": UserProfile(
                whatsapp="https://evil.test/"
            )
        }))

        self.assertNotIn("href=", html)
