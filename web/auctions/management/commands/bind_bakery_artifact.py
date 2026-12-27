import json
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from auctions.coin_bakery_publication import bind_bakery_publication_artifact
from auctions.coin_bakery_services import CoinBakeryError


class Command(BaseCommand):
    help = "Bind a locally compiled artifact to a paid order. No broadcasts."

    def add_arguments(self, parser):
        parser.add_argument("--order-id", required=True, type=UUID)
        parser.add_argument("--bundle", required=True, type=Path)

    def handle(self, *args, **options):
        try:
            bundle = json.loads(options["bundle"].read_text())
            binding = bind_bakery_publication_artifact(
                order_id=options["order_id"],
                bundle=bundle,
            )
        except (CoinBakeryError, ValueError, OSError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(json.dumps(binding, indent=2, sort_keys=True))
