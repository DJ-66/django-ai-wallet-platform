from django.test import SimpleTestCase
from django.utils import translation


class BakeryLocalizationTests(SimpleTestCase):

    def test_storefront_translation_labels(self):
        messages = {
            "Coin Rebrands": (
                "Rediseño de monedas",
                "Redesign de moedas",
            ),
            "Find Your @Name": (
                "Encuentra tu @Nombre",
                "Encontre seu @Nome",
            ),
            "Maximum budget": (
                "Presupuesto máximo",
                "Orçamento máximo",
            ),
            "Purchase mode": (
                "Modalidad de compra",
                "Modalidade de compra",
            ),
            "For Me": (
                "Para mí",
                "Para mim",
            ),
            "Send as Gift": (
                "Enviar como regalo",
                "Enviar como presente",
            ),
            "Check @Name / Lock Quote": (
                "Verificar @Nombre / Fijar cotización",
                "Verificar @Nome / Fixar cotação",
            ),
        }

        for language, index in (("es", 0), ("pt", 1)):
            with translation.override(language):
                for message, expected in messages.items():
                    with self.subTest(
                        language=language,
                        message=message,
                    ):
                        self.assertEqual(
                            translation.gettext(message),
                            expected[index],
                        )

    def test_parameterized_storefront_translations(self):
        for language in ("es", "pt"):
            with translation.override(language):
                for message, values in (
                    (
                        "Available wallet: %(credits)s credits.",
                        {"credits": 5000},
                    ),
                    (
                        "BUY @%(handle)s FOUNDER BUNDLE",
                        {"handle": "mia"},
                    ),
                    (
                        "BUY @%(handle)s GIFT BUNDLE",
                        {"handle": "mia"},
                    ),
                ):
                    with self.subTest(
                        language=language,
                        message=message,
                    ):
                        translated = translation.gettext(message)

                        self.assertNotEqual(
                            translated, message
                        )

                        rendered = translated % values

                        for value in values.values():
                            self.assertIn(str(value), rendered)

    def test_english_storefront_labels_preserved(self):
        with translation.override("en"):
            for message in (
                "Coin Rebrands",
                "Find Your @Name",
                "Maximum budget",
                "Purchase mode",
                "For Me",
                "Send as Gift",
                "Check @Name / Lock Quote",
            ):
                self.assertEqual(
                    translation.gettext(message),
                    message,
                )
