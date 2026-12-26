import json

from django.core.management.base import BaseCommand, CommandError

from auctions.models import PaymentIntent


class Command(BaseCommand):
    help = (
        "List unverified historical SUI Coin Rebrand recovery claims. "
        "Read-only; no settlement or fulfillment."
    )

    def add_arguments(self, parser):
        parser.add_argument("--payment-intent-id", type=int)
        parser.add_argument("--after-id", type=int, default=0)
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 1000:
            raise CommandError("Limit must be between 1 and 1000.")

        rows = PaymentIntent.objects.filter(
            purpose="platform_service",
            settlement_source=PaymentIntent.SETTLEMENT_SUI,
            vending_product__product_key="founder-coin-rebrand",
            vending_product__fulfillment_type="coin_rebrand",
            metadata__service="founder_coin_rebrand",
            metadata__payment_method="sui",
            metadata__has_key="sui_recovery_claims",
            pk__gt=options["after_id"],
        ).order_by("pk")

        if options["payment_intent_id"] is not None:
            rows = rows.filter(pk=options["payment_intent_id"])

        for intent in rows[:limit]:
            metadata = intent.metadata or {}
            self.stdout.write(json.dumps({
                "payment_intent_id": intent.pk,
                "purchaser_id": intent.user_id,
                "payment_status": intent.status,
                "asset_id": metadata.get("asset_id"),
                "claims": metadata.get("sui_recovery_claims", []),
                "verification": "not_established_by_claim",
                "manual_review_only": True,
            }, sort_keys=True))
