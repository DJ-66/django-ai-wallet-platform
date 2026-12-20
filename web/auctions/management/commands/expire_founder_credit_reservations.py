from django.core.management.base import BaseCommand
from django.utils import timezone

from auctions.founder_cart_services import (
    expire_founder_vending_reservations,
)
from auctions.models import FounderCartItem


class Command(BaseCommand):
    help = "Release safely expired credit-funded Founder reservations."

    def handle(self, *args, **options):
        now = timezone.now()

        released = expire_founder_vending_reservations(
            now=now,
            credits_only=True,
        )

        remaining = FounderCartItem.objects.filter(
            status=FounderCartItem.STATUS_QUOTED,
            reservation_expires_at__lte=now,
        ).count()

        self.stdout.write(
            f"founder_reservations_expired={released} "
            f"remaining_expired_for_review={remaining}"
        )
