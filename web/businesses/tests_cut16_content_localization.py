import os
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase
from django.template.loader import get_template, render_to_string
from django.utils import timezone, translation

from auctions.models import Event
from .models import BusinessListing, BusinessUpdate, BusinessMedia, BusinessContentTranslation
from .content_localization import (
    localized_field, process_source, next_source, run_batch,
    run_worker_batch, _translate,
)


def fake_translate(value, language, provider):
    return f"{language}: {value}"


class BusinessContentLocalizationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username="localization-owner")
        cls.business = BusinessListing.objects.create(
            name="FANZ Bakery", industry="services", description="Fresh bread 24/7",
            owner=cls.user, is_claimed=True,
        )
        cls.update = BusinessUpdate.objects.create(
            business=cls.business, author=cls.user, title="Today",
            body="Order at fanz.to/dj", scheduled_for=timezone.now(),
        )
        cls.event = Event.objects.create(
            business=cls.business, creator=cls.user, title="Market",
            description="Free admission", start_at=timezone.now()+timedelta(days=1),
            location="Encarnacion",
        )
        cls.media = BusinessMedia.objects.create(
            business=cls.business, image="businesses/media/demo.jpg",
            caption="Coffee and bread",
        )

    def qualify(self, obj, lang="es"):
        return process_source(obj, lang, translator=fake_translate, provider=object())

    def test_all_sources_and_original_fields(self):
        for obj, field in [(self.business, "description"), (self.update, "body"),
                           (self.event, "title"), (self.media, "caption")]:
            source = getattr(obj, field)
            for lang in ("en","es","pt"):
                with self.subTest(model=type(obj).__name__, lang=lang):
                    self.assertEqual(self.qualify(obj, lang), "translated")
                    fresh = type(obj).objects.get(pk=obj.pk)
                    self.assertEqual(localized_field(fresh,field,lang), f"{lang}: {source}")
                    self.assertEqual(getattr(fresh,field),source)
        self.assertEqual(BusinessContentTranslation.objects.count(),12)
        self.assertEqual(localized_field(self.business,"name","es"), "FANZ Bakery")
        self.assertEqual(localized_field(self.event,"location","pt"),"Encarnacion")

    def test_stale_source_fallback_and_refresh(self):
        self.qualify(self.business)
        self.business.description="New bread"
        self.business.save()
        self.assertEqual(localized_field(self.business,"description","es"),"New bread")
        self.assertEqual(next_source(BusinessListing,"es").pk,self.business.pk)
        self.assertEqual(self.qualify(self.business),"translated")
        fresh=BusinessListing.objects.get(pk=self.business.pk)
        self.assertEqual(localized_field(fresh,"description","es"),"es: New bread")

    def test_unchanged_text_reused_after_nontext_edit(self):
        self.qualify(self.business)
        self.business.city="New City"
        self.business.save()
        self.assertEqual(next_source(BusinessListing,"es").pk,self.business.pk)
        with patch("businesses.content_localization._translate",side_effect=AssertionError("LLM should not run")):
            self.assertEqual(process_source(self.business,"es",provider=object()),"reused")
        self.assertIsNone(next_source(BusinessListing,"es"))

    def test_retry_cooldown_and_new_source(self):
        def fail(*args): raise RuntimeError("synthetic failure")
        self.assertEqual(process_source(self.media,"pt",translator=fail,provider=object()),"retry")
        row=self.media.content_translations.get(language="pt")
        self.assertFalse(row.is_complete)
        self.assertGreater(row.next_retry_at,timezone.now())
        self.assertIsNone(next_source(BusinessMedia,"pt"))
        self.assertEqual(localized_field(self.media,"caption","pt"),"Coffee and bread")
        self.media.caption="Updated caption"
        self.media.save()
        self.assertEqual(self.qualify(self.media,"pt"),"translated")

    def test_source_changed_during_inference_not_saved(self):
        def change_source(value, lang, provider):
            current=BusinessListing.objects.get(pk=self.business.pk)
            current.description="Changed during inference"
            current.save()
            return "Stale result"
        self.assertEqual(process_source(self.business,"es",translator=change_source,provider=object()),"stale")
        self.assertFalse(self.business.content_translations.exists())

    def test_round_robin_batch_and_visibility(self):
        result=run_batch(translator=fake_translate,provider=object())
        self.assertEqual(result,{"translated":4})
        self.update.is_published=False
        self.update.save()
        self.assertIsNone(next_source(BusinessUpdate,"pt"))

    def test_constraints_and_delete_cascade(self):
        self.qualify(self.business)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BusinessContentTranslation.objects.create(
                language="es", source_hash="x", source_updated_at=timezone.now(),
                business=self.business,
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            BusinessContentTranslation.objects.create(
                language="es", source_hash="x", source_updated_at=timezone.now(),
                business=self.business, event=self.event,
            )
        self.business.delete()
        self.assertFalse(BusinessContentTranslation.objects.exists())

    def test_templates_no_network_and_language_switch(self):
        self.qualify(self.update,"es")
        self.qualify(self.event,"pt")
        self.qualify(self.media,"es")
        with patch("businesses.content_localization.LocalizationOllamaProvider") as provider:
            with translation.override("es"):
                update=BusinessUpdate.objects.get(pk=self.update.pk)
                html=render_to_string("businesses/_business_update_card.html",{"update":update,"fan_count":0})
                self.assertIn("es: Today",html)
            with translation.override("pt"):
                from businesses.content_localization import localized_field
                self.assertEqual(localized_field(Event.objects.get(pk=self.event.pk),"title"),"pt: Market")
            provider.assert_not_called()

class ContentWorkerTests(SimpleTestCase):
    def test_numeric_facts(self):
        with patch("businesses.content_localization.translate_profile_text",return_value="Abierto 25/7"):
            with self.assertRaises(ValueError):
                _translate("Open 24/7","es",object())

    def test_worker_feature_gate(self):
        from types import SimpleNamespace
        cmd=SimpleNamespace(stdout=StringIO(),stderr=StringIO())
        with patch("businesses.content_localization.run_batch",return_value={"translated":4}) as run:
            with patch.dict(os.environ,{"FANZ_BUSINESS_LOCALIZATION_ENABLED":"0"}):
                run_worker_batch(cmd,{})
            with patch.dict(os.environ,{"FANZ_BUSINESS_LOCALIZATION_ENABLED":"1"}):
                run_worker_batch(cmd,{"username":"owner"})
                run.assert_not_called()
                run_worker_batch(cmd,{})
            run.assert_called_once()
            self.assertIn("BUSINESS_LOCALIZATION=",cmd.stdout.getvalue())

    def test_template_syntax(self):
        for path in (
            "businesses/business_detail.html",
            "businesses/_business_update_card.html",
            "businesses/_business_gallery.html",
            "auctions/includes/_event.html",
            "auctions/events/event_list.html",
            "auctions/events/event_detail.html",
        ):
            get_template(path)
