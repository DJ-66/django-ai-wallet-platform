from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from auctions.models import UserProfile


class GuestSearchTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.creator = get_user_model().objects.create_user(
            username="guestsearchcreator"
        )
        UserProfile.objects.get_or_create(user=cls.creator)

    def test_guest_search_all_languages(self):
        for lang in ("en", "es", "pt"):
            with self.subTest(language=lang):
                response = self.client.get(
                    reverse("fanz_search"),
                    {"q": self.creator.username, "lang": lang},
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(
                    response, "@guestsearchcreator"
                )

    def test_guest_empty_search(self):
        response = self.client.get(reverse("fanz_search"))
        self.assertEqual(response.status_code, 200)

    def test_authenticated_search(self):
        self.client.force_login(self.creator)
        response = self.client.get(
            reverse("fanz_search"),
            {"q": self.creator.username},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "@guestsearchcreator")

    def test_guest_personal_destinations_hidden(self):
        for query in ("wallet", "node"):
            with self.subTest(query=query):
                response = self.client.get(
                    reverse("fanz_search"), {"q": query}
                )
                self.assertEqual(response.status_code, 200)
                self.assertFalse(
                    response.context["search_groups"]["destinations"]
                )

    def test_authenticated_personal_destinations_preserved(self):
        self.client.force_login(self.creator)
        for query in ("wallet", "node"):
            with self.subTest(query=query):
                response = self.client.get(
                    reverse("fanz_search"), {"q": query}
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn(
                    query,
                    [
                        row["id"]
                        for row in response.context[
                            "search_groups"
                        ]["destinations"]
                    ],
                )
