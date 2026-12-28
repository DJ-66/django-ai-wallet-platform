from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from auctions.wallet_provisioning import provision_wallet


class Command(BaseCommand):
    help = "Provision active wallets without issuing financial rewards."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        users = get_user_model().objects.filter(
            is_active=True
        ).order_by("pk")

        total = users.count()

        if not options["apply"]:
            self.stdout.write(f"Active accounts: {total}")
            self.stdout.write("Audit only; no records modified.")
            return

        completed = 0
        failed = 0

        for user in users.iterator():
            try:
                provision_wallet(user)
                completed += 1
            except Exception:
                failed += 1

        self.stdout.write(f"Accounts processed: {completed}")
        self.stdout.write(f"Accounts failed: {failed}")
        self.stdout.write("Signup/referral bonuses issued: NONE")

        if failed:
            raise CommandError(
                "Some wallet provisioning operations require review."
            )
