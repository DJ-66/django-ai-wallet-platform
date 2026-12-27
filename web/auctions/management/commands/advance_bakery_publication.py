import json
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from auctions.coin_bakery_publication import (
    advance_bakery_publication, complete_bakery_publication,
)
from auctions.coin_bakery_services import CoinBakeryError
from auctions.sui_adapter import SuiAdapterError


class Command(BaseCommand):
    help = "Advance one authorized Bakery publication journal stage."

    def add_arguments(self, parser):
        parser.add_argument("--order-id", required=True, type=UUID)
        parser.add_argument("--bundle", required=True, type=Path)
        parser.add_argument(
            "--action",
            required=True,
            choices=[
                "accept", "prepare", "submit",
                "reconcile", "register", "metadata", "finalize",
            ],
        )

    def handle(self, *args, **options):
        try:
            arguments = {
                "order_id": options["order_id"],
                "bundle": json.loads(options["bundle"].read_text()),
            }

            if options["action"] == "finalize":
                result = complete_bakery_publication(**arguments)
            else:
                result = advance_bakery_publication(
                    **arguments, action=options["action"]
                )
        except (
            CoinBakeryError, SuiAdapterError, OSError, ValueError,
        ) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(json.dumps(result, sort_keys=True, indent=2))
