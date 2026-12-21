from PIL import Image
from django.test import SimpleTestCase
from core.image_utils import add_fanz_platform_footer


class FanzFooterBrandingTests(SimpleTestCase):

    def setUp(self):
        self.source = Image.new(
            "RGBA", (800, 600), (30, 40, 50, 255)
        )

    def footer_colors(self, image):
        footer = image.crop(
            (0, 600, image.width, image.height)
        )
        return set(footer.getdata())

    def test_red_heart_and_yellow_branding(self):
        for heart in ("❤", "♥"):
            with self.subTest(heart=heart):
                result = add_fanz_platform_footer(
                    self.source,
                    text=f"{heart} Fanz.to/yoga",
                )

                colors = self.footer_colors(result)

                self.assertIn((255, 45, 65, 255), colors)
                self.assertIn((234, 255, 0, 255), colors)
                self.assertIn((0, 0, 0, 255), colors)

    def test_existing_image_content_is_preserved(self):
        result = add_fanz_platform_footer(
            self.source,
            text="❤ Fanz.to/travel",
        )

        self.assertEqual(result.width, self.source.width)

        self.assertEqual(
            result.height,
            self.source.height + max(
                72, int(self.source.width * 0.085)
            ),
        )

        original_region = result.crop(
            (0, 0, self.source.width, self.source.height)
        )

        self.assertEqual(
            original_region.tobytes(),
            self.source.tobytes(),
        )

    def test_footer_without_heart_remains_yellow(self):
        result = add_fanz_platform_footer(
            self.source,
            text="Fanz.to",
        )

        colors = self.footer_colors(result)

        self.assertIn((234, 255, 0, 255), colors)
        self.assertNotIn((255, 45, 65, 255), colors)
