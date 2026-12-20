"""Run one bounded public AutoPost publishing cycle."""

import json
import os

from django.core.management.base import BaseCommand, CommandError

from auctions.ai_services.autopost_public_scheduler import (
    recover_unavailable_public_media,
    schedule_public_autoposts,
    finalize_one_public_autopost,
)
from auctions.ai_services.autopost_runner import process_next_autopost


class Command(BaseCommand):
    help = "Process one feature-gated public AutoPost cycle."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=20,
            help="Maximum account or media recovery checks per cycle.",
        )

    def handle(self, *args, **options):
        limit = options["limit"]

        if not 1 <= limit <= 100:
            raise CommandError("Limit must be between 1 and 100.")

        enabled = os.environ.get(
            "FANZ_AUTOPOST_PUBLIC_WORKER_ENABLED",
            "false",
        ).strip().lower() in ("1", "true", "yes", "on")

        if not enabled:
            self.stdout.write("public_autopost_worker=disabled")
            return

        recovered = recover_unavailable_public_media(limit=limit)
        scheduled = schedule_public_autoposts(limit=limit)
        finalized = finalize_one_public_autopost()

        prepared = process_next_autopost(
            billing_mode="pay_per_post"
        )

        # Avoid exposing raw provider errors in routine worker output.
        prepared = {
            key: value
            for key, value in prepared.items()
            if key in ("status", "publication_id")
        }

        self.stdout.write(json.dumps({
            "public_autopost_worker": "enabled",
            "recovered": recovered,
            "scheduled": scheduled,
            "finalized": finalized,
            "prepared": prepared,
        }, sort_keys=True))
