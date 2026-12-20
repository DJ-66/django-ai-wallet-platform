from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from auctions.event_visibility import (
    public_event_queryset,
    public_event_visibility_q,
)
from auctions.forms import EventForm
from auctions.models import Event, EventComment
from businesses.models import BusinessListing


class EventsV2Tests(TestCase):

    def setUp(self):
        User = get_user_model()

        self.owner = User.objects.create_user(
            username="eventowner"
        )

        self.creator = User.objects.create_user(
            username="eventcreator"
        )

        self.guest = User.objects.create_user(
            username="eventguest"
        )

        self.business = BusinessListing.objects.create(
            name="Synthetic Language Club",
            industry="services",
            owner=self.owner,
            is_claimed=True,
        )

        self.start = (
            timezone.now() + timedelta(days=1)
        ).replace(second=0, microsecond=0)

        self.event = Event.objects.create(
            creator=self.creator,
            business=self.business,
            title="Language exchange",
            description="Practice English and Spanish.",
            start_at=self.start,
            end_at=self.start + timedelta(hours=2),
            recurrence_frequency="weekly",
            recurrence_weekdays=[
                timezone.localtime(self.start).weekday()
            ],
        )

    def url(self, name, *args):
        return reverse(name, args=[self.event.pk, *args])

    def comment(self, text="Hello @eventowner"):
        return EventComment.objects.create(
            event=self.event,
            user=self.guest,
            content=text,
        )

    def test_recurring_visibility_after_first_date(self):
        now = self.start + timedelta(days=2)

        event = public_event_queryset(
            now=now
        ).get(pk=self.event.pk)

        self.assertEqual(
            timezone.localtime(event.occurrence_start_at).date(),
            timezone.localtime(self.start).date() + timedelta(days=7),
        )

        self.assertTrue(
            Event.objects.filter(
                public_event_visibility_q(now),
                pk=self.event.pk,
            ).exists()
        )

        self.assertEqual(Event.objects.count(), 1)

    def test_expired_series_not_public(self):
        self.event.recurrence_until = (
            timezone.localtime(self.start).date()
        )
        self.event.save()

        self.assertFalse(
            public_event_queryset(
                now=self.start+timedelta(days=2)
            ).filter(pk=self.event.pk).exists()
        )

    def test_public_discussion_and_signup(self):
        self.comment()

        response = self.client.get(
            self.url("event_detail") + "?lang=en"
        )

        self.assertContains(response, "Community Discussion")
        self.assertContains(response, "Create a Free FANZ Account")
        self.assertContains(response, "@eventguest")
        self.assertContains(response, reverse("signup"))

    def test_guest_can_post_without_credit_charge(self):
        self.client.force_login(self.guest)

        response = self.client.post(
            self.url("add_event_comment"),
            {"content": "Hello @eventowner"},
        )

        self.assertEqual(response.status_code, 302)

        comment = EventComment.objects.get(event=self.event)
        self.assertEqual(comment.user, self.guest)
        self.assertEqual(comment.content, "Hello @eventowner")

    def test_anonymous_cannot_post(self):
        response = self.client.post(
            self.url("add_event_comment"),
            {"content": "Anonymous message"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(EventComment.objects.exists())

    def test_get_cannot_post(self):
        self.client.force_login(self.guest)

        response = self.client.get(
            self.url("add_event_comment")
        )

        self.assertEqual(response.status_code, 405)
        self.assertFalse(EventComment.objects.exists())

    def test_csrf_required(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.guest)

        response = client.post(
            self.url("add_event_comment"),
            {"content": "Missing CSRF token"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(EventComment.objects.exists())

    def test_discussion_can_be_disabled(self):
        self.event.discussion_enabled = False
        self.event.save()

        self.client.force_login(self.guest)

        response = self.client.post(
            self.url("add_event_comment"),
            {"content": "Not allowed"},
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(EventComment.objects.exists())

    def test_reply_is_scoped_to_same_event(self):
        parent = self.comment()

        self.client.force_login(self.owner)

        response = self.client.post(
            self.url("add_event_comment"),
            {
                "content": "Welcome!",
                "parent_id": parent.pk,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            EventComment.objects.filter(
                parent=parent,
                event=self.event,
                user=self.owner,
            ).exists()
        )

        other = Event.objects.create(
            creator=self.owner,
            title="Other event",
            description="Separate discussion",
            start_at=self.start,
        )

        response = self.client.post(
            reverse("add_event_comment", args=[other.pk]),
            {
                "content": "Cross-event reply",
                "parent_id": parent.pk,
            },
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(other.comments.exists())

    def test_comment_moderation(self):
        comment = self.comment()

        url = self.url(
            "delete_event_comment", comment.pk
        )

        self.client.force_login(self.creator)
        self.assertEqual(self.client.post(url).status_code, 404)

        comment.refresh_from_db()
        self.assertIsNone(comment.deleted_at)

        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(url).status_code, 302)

        comment.refresh_from_db()
        self.assertIsNotNone(comment.deleted_at)
        self.assertEqual(comment.content, "")

    def test_author_can_remove_own_comment(self):
        comment = self.comment()

        self.client.force_login(self.guest)

        response = self.client.post(
            self.url("delete_event_comment", comment.pk)
        )

        self.assertEqual(response.status_code, 302)

        comment.refresh_from_db()
        self.assertIsNotNone(comment.deleted_at)

    def test_skip_preserves_event_and_discussion(self):
        comment = self.comment()

        self.client.force_login(self.owner)

        occurrence_date = (
            timezone.localtime(self.start).date().isoformat()
        )

        response = self.client.post(
            self.url("skip_event_occurrence"),
            {"occurrence_date": occurrence_date},
        )

        self.assertEqual(response.status_code, 302)

        self.event.refresh_from_db()

        self.assertIn(
            occurrence_date,
            self.event.recurrence_skipped_dates,
        )

        self.assertEqual(
            timezone.localtime(
                self.event.next_scheduled_occurrence().start_at
            ).date(),
            timezone.localtime(self.start).date()+timedelta(days=7),
        )

        self.assertTrue(
            EventComment.objects.filter(pk=comment.pk).exists()
        )

        response = self.client.post(
            self.url("skip_event_occurrence"),
            {"occurrence_date": occurrence_date},
        )

        self.assertEqual(response.status_code, 400)

    def test_current_business_owner_can_manage_event(self):
        self.client.force_login(self.owner)

        response = self.client.get(
            self.url("event_detail") + "?lang=en"
        )

        self.assertContains(
            response, self.url("edit_event")
        )

        self.assertContains(
            response, self.url("delete_event")
        )

        self.client.force_login(self.creator)

        response = self.client.get(
            self.url("event_detail") + "?lang=en"
        )

        self.assertNotContains(
            response, self.url("delete_event")
        )

        self.assertEqual(
            self.client.post(
                self.url("delete_event")
            ).status_code,
            404,
        )

    def test_event_form_weekly_validation(self):
        form = EventForm(
            data={
                "business": self.business.pk,
                "event_type": "general",
                "title": "Weekly meeting",
                "description": "Language practice",
                "start_at": "2027-01-04T17:00",
                "end_at": "2027-01-04T19:00",
                "recurrence_frequency": "weekly",
                "recurrence_weekdays": ["0"],
                "discussion_enabled": "True",
            },
            user=self.owner,
        )

        self.assertTrue(form.is_valid(), form.errors)

        self.assertEqual(
            form.cleaned_data["recurrence_weekdays"],
            [0],
        )

    def test_existing_event_defaults(self):
        event = Event.objects.create(
            creator=self.owner,
            title="One-time meeting",
            description="Original event behavior",
            start_at=self.start,
        )

        self.assertEqual(event.recurrence_frequency, "once")
        self.assertTrue(event.discussion_enabled)

    def test_localized_event_discussion_and_form(self):
        self.client.force_login(self.owner)

        for lang, heading, monday in [
            ("en", "Community Discussion", "Monday"),
            ("es", "Conversación comunitaria", "Lunes"),
            ("pt", "Conversa da comunidade", "Segunda-feira"),
        ]:
            response = self.client.get(
                self.url("event_detail") + f"?lang={lang}"
            )
            self.assertContains(response, heading)
            self.assertContains(response, "@host")

            response = self.client.get(
                self.url("edit_event") + f"?lang={lang}"
            )

            self.assertContains(response, monday)

            self.assertContains(
                response,
                'class="event-weekday-option"',
                count=7,
            )

    def test_comment_mentions_and_html_escaping(self):
        self.comment(
            "Hello @eventowner <script>alert(12345)</script>"
        )

        response = self.client.get(
            self.url("event_detail") + "?lang=en"
        )

        self.assertContains(
            response,
            reverse(
                "resolve_mention",
                kwargs={"username": "eventowner"},
            ),
        )

        self.assertNotContains(
            response,
            "<script>alert(12345)</script>",
        )

    def test_localized_event_discussion_and_form(self):
        self.client.force_login(self.owner)

        for lang, heading, monday in [
            ("en", "Community Discussion", "Monday"),
            ("es", "Conversación comunitaria", "Lunes"),
            ("pt", "Conversa da comunidade", "Segunda-feira"),
        ]:
            response = self.client.get(
                self.url("event_detail") + f"?lang={lang}"
            )
            self.assertContains(response, heading)
            self.assertContains(response, "@host")

            response = self.client.get(
                self.url("edit_event") + f"?lang={lang}"
            )

            self.assertContains(response, monday)

            self.assertContains(
                response,
                'class="event-weekday-option"',
                count=7,
            )

    def test_comment_mentions_and_html_escaping(self):
        self.comment(
            "Hello @eventowner <script>alert(12345)</script>"
        )

        response = self.client.get(
            self.url("event_detail") + "?lang=en"
        )

        self.assertContains(
            response,
            reverse(
                "resolve_mention",
                kwargs={"username": "eventowner"},
            ),
        )

        self.assertNotContains(
            response,
            "<script>alert(12345)</script>",
        )
