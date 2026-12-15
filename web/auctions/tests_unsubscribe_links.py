"""CUT03: Essential email unsubscribe footer regression tests."""

from types import SimpleNamespace
from unittest.mock import patch

from django.core import mail
from django.test import SimpleTestCase, override_settings
from django.utils.translation import override


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"
)
class EssentialEmailUnsubscribeTests(SimpleTestCase):

    def setUp(self):
        mail.get_connection()
        mail.outbox.clear()

        self.user = SimpleNamespace(
            pk=7318,
            username="synthetic_buyer",
            email="buyer@example.com",
        )

        self.auction = SimpleNamespace(
            title="Synthetic auction",
            winner=self.user,
            digital_item=SimpleNamespace(
                title="Synthetic item",
                delivery_url="https://example.com/delivery/",
            ),
        )

        self.link = "https://example.com/optional-unsubscribe/"

    def senders(self, language):
        from auctions.views import send_buy_now_email
        from auctions.services import send_winner_email
        from auctions.management.commands.process_auctions import (
            send_winner_email as command_winner_email,
        )
        from auctions.wallet_setup import send_welcome_email

        return (
            (
                "buy_now",
                lambda: send_buy_now_email(
                    self.auction, self.user, 150
                ),
            ),
            (
                "winner_service",
                lambda: send_winner_email(self.auction),
            ),
            (
                "winner_command",
                lambda: command_winner_email(self.auction),
            ),
            (
                "welcome",
                lambda: send_welcome_email(
                    self.user, language=language
                ),
            ),
        )

    def assert_delivered(self):
        self.assertEqual(len(mail.outbox), 1)

        message = mail.outbox[0]

        self.assertEqual(message.to, [self.user.email])
        self.assertEqual(len(message.alternatives), 1)

        html, mimetype = message.alternatives[0]

        self.assertEqual(mimetype, "text/html")

        return message.body, html

    def test_all_senders_include_html_and_text_links(self):
        with override("en"):
            for name, sender in self.senders("en"):
                with self.subTest(sender=name):
                    mail.outbox.clear()

                    with patch(
                        "auctions.email_preferences.unsubscribe_url",
                        return_value=self.link,
                    ) as helper:
                        sender()

                    helper.assert_called_once_with(self.user)

                    text, html = self.assert_delivered()

                    self.assertIn(self.link, text)
                    self.assertIn(
                        f'href="{self.link}"', html
                    )

    def test_all_senders_survive_optional_link_failure(self):
        with override("en"):
            for name, sender in self.senders("en"):
                with self.subTest(sender=name):
                    mail.outbox.clear()

                    with patch(
                        "auctions.email_preferences.unsubscribe_url",
                        side_effect=RuntimeError(
                            "Synthetic helper failure"
                        ),
                    ):
                        with self.assertLogs(
                            "auctions.email_preferences",
                            level="WARNING",
                        ):
                            sender()

                    text, html = self.assert_delivered()

                    self.assertNotIn(self.link, text)
                    self.assertNotIn(self.link, html)

                    self.assertNotIn(
                        "Unsubscribe from optional FANZ emails",
                        html,
                    )

    def test_translated_footers_in_all_senders(self):
        expected = {
            "en": "Unsubscribe from optional FANZ emails",
            "es": "Cancelar suscripción a correos opcionales de FANZ",
            "pt": "Cancelar inscrição em e-mails opcionais do FANZ",
        }

        for language, wording in expected.items():
            with override(language):
                for name, sender in self.senders(language):
                    with self.subTest(
                        language=language, sender=name
                    ):
                        mail.outbox.clear()

                        with patch(
                            "auctions.email_preferences.unsubscribe_url",
                            return_value=self.link,
                        ):
                            sender()

                        text, html = self.assert_delivered()

                        self.assertIn(wording, text)
                        self.assertIn(wording, html)
                        self.assertIn(self.link, text)
                        self.assertIn(
                            f'href="{self.link}"', html
                        )
