from html.parser import HTMLParser
from types import SimpleNamespace as Obj

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db import IntegrityError, transaction
from django.template.loader import render_to_string
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import translation

from .models import BusinessListing, BusinessRating


class GalleryParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and "data-fanz-lightbox" in attrs:
            self.links.append(attrs)


class BusinessGalleryTests(SimpleTestCase):
    def render_gallery(self, owner=False, count=8):
        seller = Obj(pk=17)
        business = Obj(pk=33, slug="sample-business", name="Demo", owner=seller)
        images = [
            Obj(pk=i, image=Obj(url=f"/media/photo-{i}.jpg"), caption=f"Photo {i}")
            for i in range(1, count + 1)
        ]
        html = render_to_string(
            "businesses/_business_gallery.html",
            {"business": business, "gallery_images": images,
             "request": Obj(user=seller if owner else AnonymousUser()), "csrf_token": "test-token"},
        )
        parser = GalleryParser()
        parser.feed(html)
        return html, parser.links

    def test_single_preview_all_photos_grouped(self):
        html, links = self.render_gallery()
        self.assertEqual(len(links), 8)
        self.assertEqual(sum("hidden" not in a for a in links), 1)
        self.assertEqual({a["data-fanz-lightbox-group"] for a in links}, {"business-gallery-33"})
        self.assertEqual([a["href"] for a in links], [f"/media/photo-{i}.jpg" for i in range(1,9)])
        self.assertNotIn('name="media_ids"', html)

    def test_owner_management_remains_available(self):
        html, links = self.render_gallery(owner=True)
        self.assertEqual(len(links), 8)
        self.assertEqual(html.count('name="media_ids"'), 8)
        self.assertIn("<details", html)

    def test_zero_and_single_photo(self):
        html, links = self.render_gallery(count=0)
        self.assertEqual(links, [])
        self.assertNotIn('class="business-gallery"', html)
        _, links = self.render_gallery(count=1)
        self.assertEqual(len(links), 1)
        self.assertNotIn("hidden", links[0])


class BusinessRatingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.owner = User.objects.create_user(username="stars-owner")
        cls.fan = User.objects.create_user(username="stars-fan")
        cls.other = User.objects.create_user(username="stars-other")
        cls.business = BusinessListing.objects.create(
            name="Stars Bakery", industry="services", owner=cls.owner,
            is_claimed=True, idbd_created=True,
        )

    def setUp(self):
        self.rate = reverse("businesses:rate", args=[self.business.slug])
        self.detail = reverse("businesses:detail", args=[self.business.slug])

    def test_authentication_csrf_owner_and_invalid_values(self):
        self.assertEqual(self.client.post(self.rate, {"rating": "5"}).status_code, 302)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(self.rate, {"rating": "5"}).status_code, 403)
        self.client.force_login(self.fan)
        self.assertEqual(self.client.get(self.rate).status_code, 405)
        for value in ["", "6", "-1", "abc", "4.5"]:
            self.assertEqual(self.client.post(self.rate, {"rating": value}).status_code, 400)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.fan)
        self.assertEqual(csrf_client.post(self.rate, {"rating": "5"}).status_code, 403)
        self.assertFalse(BusinessRating.objects.exists())

    def test_update_remove_and_aggregate(self):
        self.client.force_login(self.fan)
        self.assertEqual(self.client.post(self.rate, {"rating": "5"}).status_code, 302)
        self.assertEqual(self.client.post(self.rate, {"rating": "4"}).status_code, 302)
        self.assertEqual(BusinessRating.objects.count(), 1)
        self.client.force_login(self.other)
        self.client.post(self.rate, {"rating": "2"})
        response = self.client.get(self.detail)
        self.assertEqual(response.context["rating_count"], 2)
        self.assertEqual(response.context["rating_average"], 3)
        self.assertEqual(response.context["my_rating"], 2)
        self.client.post(self.rate, {"rating": "0"})
        self.assertEqual(BusinessRating.objects.count(), 1)

    def test_database_constraints(self):
        BusinessRating.objects.create(business=self.business, user=self.fan, rating=5)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BusinessRating.objects.create(business=self.business, user=self.fan, rating=3)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BusinessRating.objects.create(business=self.business, user=self.other, rating=6)

    def test_ownership_change_preserves_ratings_and_excludes_owner_vote(self):
        BusinessRating.objects.create(business=self.business, user=self.fan, rating=5)
        BusinessRating.objects.create(business=self.business, user=self.other, rating=3)
        self.business.owner = self.fan
        self.business.idbd_created = False
        self.business.save(update_fields=["owner", "idbd_created"])
        self.client.force_login(self.fan)
        response = self.client.get(self.detail)
        self.assertEqual(response.context["rating_count"], 1)
        self.assertEqual(response.context["rating_average"], 3)
        self.assertEqual(BusinessRating.objects.count(), 2)
        self.assertEqual(self.client.post(self.rate, {"rating": "4"}).status_code, 403)

    def test_languages_and_join_cta(self):
        for lang in ("en", "es", "pt"):
            with translation.override(lang):
                html = render_to_string("businesses/_business_rating.html", {
                    "business": self.business, "rating_count": 0,
                    "request": Obj(user=AnonymousUser(), path=self.detail),
                })
                self.assertIn(translation.gettext("Join FANZ to leave a rating"), html)
                self.assertNotIn('name="rating"', html)
