import json
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from auctions.coin_bakery_publication import bakery_publication_request
from auctions.coin_bakery_services import CoinBakeryError


class Command(BaseCommand):
    help = "Export a verified paid Bakery order. No blockchain calls."

    def add_arguments(self, parser):
        parser.add_argument("--order-id", required=True, type=UUID)

    def handle(self, *args, **options):
        try:
            request = bakery_publication_request(options["order_id"])
        except CoinBakeryError as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(json.dumps(request, sort_keys=True, indent=2))
