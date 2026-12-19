from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, override_settings

from auctions.management.commands import process_auctions as task


@override_settings(
    AUCTION_RELIST_DAYS=3,
    AUCTION_DURATION_DAYS=15,
)
class AuctionRelistIsolationTests(SimpleTestCase):

    def test_blocked_founder_does_not_prevent_relisting(self):
        blocked = SimpleNamespace(pk=1954)
        valid = SimpleNamespace(pk=1953)

        ordinary = MagicMock()
        ordinary.starting_price = 5
        ordinary.status = "ended"

        stdout = StringIO()
        stderr = StringIO()

        with (
            patch.object(
                task.Auction.objects, "filter",
                side_effect=[[], [ordinary]],
            ),
            patch.object(
                task.FounderListing.objects, "filter",
                return_value=[blocked, valid],
            ),
            patch.object(
                task.FavoriteAuction.objects, "filter",
            ),
            patch.object(
                task, "close_founder_blind_listing",
                side_effect=[
                    ValidationError(
                        "Founder property is not currently listed."
                    ),
                    None,
                ],
            ) as close,
        ):
            task.Command(
                stdout=stdout, stderr=stderr
            ).handle()

        self.assertEqual(close.call_count, 2)
        self.assertEqual(ordinary.status, "live")
        self.assertEqual(ordinary.current_price, 5)
        self.assertIsNone(ordinary.winner)
        self.assertEqual(
            (ordinary.ends_at - ordinary.starts_at).days, 15
        )
        ordinary.save.assert_called_once()

        self.assertIn("1954", stderr.getvalue())
        self.assertIn("operator review required", stderr.getvalue())
        self.assertIn("Relisted 1 auctions", stdout.getvalue())

    def test_unexpected_settlement_error_not_suppressed(self):
        listing = SimpleNamespace(pk=1954)

        with (
            patch.object(
                task.Auction.objects, "filter",
                return_value=[],
            ) as ordinary,
            patch.object(
                task.FounderListing.objects, "filter",
                return_value=[listing],
            ),
            patch.object(
                task, "close_founder_blind_listing",
                side_effect=ValidationError(
                    "Winning Founder bid and credit hold do not match."
                ),
            ),
        ):
            with self.assertRaises(ValidationError):
                task.Command().handle()

        self.assertEqual(ordinary.call_count, 1)
