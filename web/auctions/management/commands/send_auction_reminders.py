from datetime import timedelta

from django.core.management.base import BaseCommand
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.conf import settings
from django.utils import timezone
from decimal import Decimal
from auctions.models import Auction, FavoriteAuction
from django.contrib.auth import get_user_model
from auctions.email_preferences import (
    optional_email_enabled,
    unsubscribe_url,
)



class Command(BaseCommand):
    help = "Send auction reminder emails for auctions ending within 60 minutes."

    def handle(self, *args, **options):
        now = timezone.now()
        cutoff = now + timedelta(minutes=60)

        auctions = Auction.objects.filter(
            status="live",
            ends_at__gt=now,
            ends_at__lte=cutoff,
            reminder_60_sent=False,
        )

        for auction in auctions:
            bidder_ids = auction.bids.values_list(
                "user_id", flat=True
            )

            watcher_ids = FavoriteAuction.objects.filter(
                auction=auction
            ).values_list("user_id", flat=True)

            recipient_ids = set(bidder_ids) | set(watcher_ids)

            recipients = get_user_model().objects.filter(
                pk__in=recipient_ids
            ).exclude(email="")

            for recipient in recipients:
                if not optional_email_enabled(recipient):
                    continue

                context = {
                    "auction": auction,
                    "auction_url": (
                        f"https://fanz.to/auctions/{auction.id}/"
                    ),
                    "unsubscribe_url": unsubscribe_url(recipient),
                }

                text_body = render_to_string(
                    "emails/ending_soon.txt", context
                )

                html_body = render_to_string(
                    "emails/ending_soon.html", context
                )

                email = EmailMultiAlternatives(
                    subject=f"Less than 60 minutes left: {auction.title}",
                    body=text_body,
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    to=[recipient.email],
                )

                email.attach_alternative(html_body, "text/html")
                email.send(fail_silently=True)

            auction.reminder_60_sent = True
            auction.save(update_fields=["reminder_60_sent"])

        self.stdout.write(
            self.style.SUCCESS(
                f"Processed {auctions.count()} auction reminders."
            )
        )

