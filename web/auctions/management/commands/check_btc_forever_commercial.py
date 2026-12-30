from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from auctions.btc_forever_commercial_config import (
    check_commercial_configuration,
)


class Command(BaseCommand):
    help = (
        "Validate Bitcoin Forever commercial configuration "
        "without provider access or financial execution."
    )

    def handle(self, *args, **options):
        try:
            result = check_commercial_configuration()
        except Exception:
            raise CommandError(
                "Bitcoin Forever commercial configuration "
                "is incomplete or invalid."
            ) from None

        if result["configuration_valid"] is not True:
            raise CommandError(
                "Commercial configuration validation failed."
            )

        checkout = (
            getattr(settings, "BTC_FOREVER_CHECKOUT_ENABLED", False)
            is True
        )

        self.stdout.write(
            self.style.SUCCESS(
                "PASS: Commercial configuration syntax"
            )
        )

        self.stdout.write(
            "Checkout: " + (
                "ENABLED" if checkout else "DISABLED"
            )
        )

        self.stdout.write(
            "Production transport qualification: NOT PERFORMED"
        )
        self.stdout.write("Provider requests: NONE")
        self.stdout.write("Financial execution: NONE")
