"""CUT18D V2.2C - Tests for the corrected PaymentQRPreset model."""

from django.contrib import admin
from django.core.exceptions import ValidationError
from django.test import TestCase

from .models import PaymentQRPreset


def _preset(**overrides):
    """Create an unbound PaymentQRPreset with valid defaults."""
    base = {
        "slug": "test-preset",
        "text_en": "Hello World",
        "text_es": "Hola Mundo",
        "text_pt": "Ol\u00e1 Mundo",
        "available_for_title": True,
        "available_for_subtitle": False,
        "available_for_bottom_message": False,
    }
    base.update(overrides)
    return PaymentQRPreset(**base)


class PaymentQRPresetModelTestCase(TestCase):
    """Core model validation tests for the three-field architecture."""

    def test_valid_preset_saves(self):
        before = PaymentQRPreset.objects.count()
        p = _preset()
        p.full_clean()
        p.save()
        self.assertIsNotNone(p.pk)
        self.assertEqual(
            PaymentQRPreset.objects.count(), before + 1
        )
        self.assertTrue(
            PaymentQRPreset.objects.filter(pk=p.pk).exists()
        )

    def test_duplicate_slug_full_clean(self):
        p1 = _preset(slug="dup-slug")
        p2 = _preset(slug="dup-slug")
        p1.full_clean()
        p1.save()
        with self.assertRaises(ValidationError) as ctx:
            p2.full_clean()
        self.assertIn("slug", ctx.exception.message_dict)

    def test_empty_text_en_raises(self):
        p = _preset(text_en="")
        with self.assertRaises(ValidationError) as ctx:
            p.full_clean()
        self.assertIn("text_en", ctx.exception.message_dict)

    def test_whitespace_only_es_raises(self):
        p = _preset(text_es="   \t\n  ")
        with self.assertRaises(ValidationError) as ctx:
            p.full_clean()
        self.assertIn("text_es", ctx.exception.message_dict)

    def test_empty_pt_raises(self):
        p = _preset(text_pt="")
        with self.assertRaises(ValidationError) as ctx:
            p.full_clean()
        self.assertIn("text_pt", ctx.exception.message_dict)

    def test_no_placement_enabled_raises(self):
        p = _preset(
            available_for_title=False,
            available_for_subtitle=False,
            available_for_bottom_message=False,
        )
        with self.assertRaises(ValidationError) as ctx:
            p.full_clean()
        self.assertIn("__all__", ctx.exception.message_dict)

    def test_title_strictest_60_over_fails(self):
        long_text = "A" * 61
        p = _preset(text_en=long_text)
        with self.assertRaises(ValidationError) as ctx:
            p.full_clean()
        self.assertIn("text_en", ctx.exception.message_dict)

    def test_subtitle_strictest_100_over_fails(self):
        long_text = "B" * 101
        p = _preset(
            available_for_title=False,
            available_for_subtitle=True,
            text_es=long_text,
        )
        with self.assertRaises(ValidationError) as ctx:
            p.full_clean()
        self.assertIn("text_es", ctx.exception.message_dict)

    def test_bottom_message_strictest_250_over_fails(self):
        long_text = "C" * 251
        p = _preset(
            available_for_title=False,
            available_for_bottom_message=True,
            text_pt=long_text,
        )
        with self.assertRaises(ValidationError) as ctx:
            p.full_clean()
        self.assertIn("text_pt", ctx.exception.message_dict)

    def test_subtitle_and_title_strictest_applies_60(self):
        long_text = "D" * 61
        p = _preset(
            available_for_title=True,
            available_for_subtitle=True,
            text_en=long_text,
        )
        with self.assertRaises(ValidationError) as ctx:
            p.full_clean()
        self.assertIn("text_en", ctx.exception.message_dict)

    def test_at_60_chars_succeeds(self):
        p = _preset(text_en="A" * 60)
        p.full_clean()

    def test_subtitle_at_100_succeeds(self):
        p = _preset(
            available_for_title=False,
            available_for_subtitle=True,
            text_es="B" * 100,
        )
        p.full_clean()

    def test_bottom_message_at_250_succeeds(self):
        p = _preset(
            available_for_title=False,
            available_for_bottom_message=True,
            text_pt="C" * 250,
        )
        p.full_clean()

    def test_phrase_eligible_for_multiple_placements(self):
        p = _preset(
            available_for_title=True,
            available_for_subtitle=True,
            available_for_bottom_message=True,
        )
        p.full_clean()
        self.assertEqual(p.get_text("en"), "Hello World")

    def test_get_text_en(self):
        self.assertEqual(_preset().get_text("en"), "Hello World")

    def test_get_text_es(self):
        self.assertEqual(_preset().get_text("es"), "Hola Mundo")

    def test_get_text_pt(self):
        p = _preset()
        self.assertEqual(p.get_text("pt"), "Ol\u00e1 Mundo")

    def test_get_text_ptbr_falls_back_to_pt(self):
        p = _preset()
        self.assertEqual(p.get_text("pt-BR"), "Ol\u00e1 Mundo")

    def test_get_text_unknown_falls_back_to_en(self):
        self.assertEqual(_preset().get_text("fr"), "Hello World")

    def test_get_text_PTBR_uppercase(self):
        p = _preset()
        self.assertEqual(p.get_text("PT-BR"), "Ol\u00e1 Mundo")

    def test_missing_language_falls_back_to_en(self):
        p = _preset()
        for language in (None, "", " "):
            with self.subTest(language=language):
                self.assertEqual(p.get_text(language), "Hello World")
        self.assertEqual(p.get_text(), "Hello World")

    def test_regional_language_variants(self):
        p = _preset()
        self.assertEqual(p.get_text("ES-PY"), "Hola Mundo")
        self.assertEqual(p.get_text("PT_BR"), "Olá Mundo")
        self.assertEqual(p.get_text("EN-US"), "Hello World")

    def test_exact_translation_fields(self):
        fields = {
            field.name
            for field in PaymentQRPreset._meta.fields
            if field.name.startswith("text_")
        }
        self.assertEqual(fields, {"text_en", "text_es", "text_pt"})

    def test_str_representation(self):
        p = _preset()
        p.full_clean()
        p.save()
        self.assertIn("test-preset", str(p))


class PaymentQRPresetAdminRegistrationTestCase(TestCase):
    """Test admin registration and expected ModelAdmin behavior."""

    def setUp(self):
        self.admin_cls = admin.site._registry[PaymentQRPreset]

    def test_model_registered(self):
        from .admin_payment_presets import PaymentQRPresetAdmin
        self.assertIsInstance(
            self.admin_cls,
            PaymentQRPresetAdmin,
        )

    def test_search_fields_contains_three_texts_and_slug(self):
        expected = {"slug", "text_en", "text_es", "text_pt"}
        self.assertEqual(set(self.admin_cls.search_fields), expected)

    def test_list_display_has_expected_fields(self):
        expected = [
            "slug",
            "text_en_preview",
            "text_es_preview",
            "text_pt_preview",
            "available_for_title",
            "available_for_subtitle",
            "available_for_bottom_message",
            "is_active",
            "display_order",
        ]
        self.assertEqual(tuple(self.admin_cls.list_display), tuple(expected))

    def test_no_bulk_actions(self):
        self.assertEqual(self.admin_cls.actions, ())

    def test_slug_editable_on_create(self):
        class FakeRequest:
            pass
        readonly = self.admin_cls.get_readonly_fields(FakeRequest(), obj=None)
        self.assertNotIn("slug", readonly)
        self.assertIn("created_at", readonly)
        self.assertIn("updated_at", readonly)

    def test_slug_read_only_on_edit(self):
        p = _preset()
        class FakeRequest:
            pass
        readonly = self.admin_cls.get_readonly_fields(FakeRequest(), obj=p)
        self.assertIn("slug", readonly)

    def test_has_delete_permission_disabled(self):
        class FakeRequest:
            pass
        p = _preset()
        self.assertFalse(
            self.admin_cls.has_delete_permission(FakeRequest(), obj=p),
        )
        self.assertFalse(
            self.admin_cls.has_delete_permission(FakeRequest(), obj=None),
        )

    def test_no_custom_has_add_permission_override(self):
        from .admin_payment_presets import PaymentQRPresetAdmin as cls
        self.assertNotIn(
            "has_add_permission",
            cls.__dict__,
        )

    def test_preview_truncation(self):
        long_text = "X" * 100
        p = _preset(text_en=long_text)
        result = self.admin_cls.text_en_preview(p)
        self.assertIn("\u2026", result)
