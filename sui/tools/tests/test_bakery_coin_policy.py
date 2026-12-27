import sys
import subprocess
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

from generate_bakery_coin import generate


class BakeryCoinPolicyTests(unittest.TestCase):
    def test_fixed_supply_and_safe_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            name = 'FANZ "Coin" 🧁'
            description = 'Community coin\nhttps://fanz.to/FNR/'

            package = generate(
                order_id="12345678-1234-5678-1234-567812345678",
                name=name,
                symbol="FNR",
                description=description,
                icon_url="https://fanz.to/media/coins/test.png",
                recipient_address="0x" + "3" * 64,
                output_root=directory,
            )

            source = next(
                (package / "sources").glob("*.move")
            ).read_text()

            self.assertIn("21_000_000_000_000;", source)
            self.assertIn("make_supply_fixed(treasury_cap)", source)
            self.assertIn(name.encode().hex(), source)
            self.assertIn(description.encode().hex(), source)
            self.assertNotIn(name, source)

            validator = [
                sys.executable,
                str(TOOLS / "validate_creator_coin.py"),
                str(package),
            ]

            accepted = subprocess.run(
                validator + ["--policy", "bakery-v2"],
                capture_output=True, text=True,
            )
            self.assertEqual(accepted.returncode, 0, accepted.stderr)

            rejected = subprocess.run(
                validator + ["--policy", "founder-v1"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(rejected.returncode, 0)

    def test_historical_template_preserved(self):
        source = (
            TOOLS.parent /
            "templates/fanz_creator_coin/creator_coin.move.template"
        ).read_text()

        self.assertIn("21_000_000_000_000_000;", source)
        self.assertIn("public fun version(): u64 {\n        1", source)

    def test_invalid_inputs_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            valid = {
                "order_id": "12345678-1234-5678-1234-567812345678",
                "name": "Test Coin",
                "symbol": "TEST",
                "description": "",
                "icon_url": "https://fanz.to/media/coins/test.png",
                "recipient_address": "0x" + "3" * 64,
                "output_root": directory,
            }

            for field, bad in (
                ("symbol", 'TEST"'),
                ("recipient_address", "0x" + "0" * 64),
                ("icon_url", "http://example.com/image.png"),
                ("description", "x" * 1025),
                ("order_id", "../bad"),
            ):
                with self.subTest(field=field):
                    args = dict(valid)
                    args[field] = bad
                    with self.assertRaises(ValueError):
                        generate(**args)

    def test_order_package_cannot_be_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            args = {
                "order_id": "12345678-1234-5678-1234-567812345678",
                "name": "Test Coin",
                "symbol": "TEST",
                "description": "",
                "icon_url": "https://fanz.to/media/coins/test.png",
                "recipient_address": "0x" + "3" * 64,
                "output_root": directory,
            }

            generate(**args)

            with self.assertRaises(FileExistsError):
                generate(**args)


if __name__ == "__main__":
    unittest.main()
