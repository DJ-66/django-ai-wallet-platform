"""CUT-17 PostgreSQL concurrent publication qualification."""

import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection, connections, close_old_connections
from django.test import TransactionTestCase
from django.utils import timezone

from auctions.models import (
    AutoPostPublicationBillingReceipt,
    BidWallet,
    FeedPost,
    ScheduledPublication,
    WalletTransaction,
)

from auctions.tests_phase14.test_scheduled_publications import (
    write_jpeg,
)


User = get_user_model()


class Cut17PublicationConcurrencyTests(TransactionTestCase):

    def setUp(self):
        self.assertEqual(connection.vendor, "postgresql")

        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)

        self.creator = User.objects.create_user(
            username="cut17concurrent"
        )

        self.other_creator = User.objects.create_user(
            username="cut17other"
        )

        self.platform = User.objects.get_or_create(
            username="platform"
        )[0]

        for user, credits in (
            (self.creator, 100),
            (self.other_creator, 100),
            (self.platform, 1000),
        ):
            wallet = BidWallet.objects.get_or_create(
                user=user
            )[0]

            BidWallet.objects.filter(
                pk=wallet.pk
            ).update(credits=credits)

        pilot_ids = [
            self.creator.pk,
            self.other_creator.pk,
        ] + list(range(1000000, 1000044))

        environment = patch.dict(
            "os.environ",
            {
                "FANZ_AUTOPOST_PUBLICATION_BILLING_ENABLED": "true",
                "FANZ_AUTOPOST_PUBLICATION_PILOT_IDS": json.dumps(
                    pilot_ids
                ),
            },
        )

        environment.start()
        self.addCleanup(environment.stop)

    def make_publication(self, creator, key):
        relative = f"{key}.jpg"
        write_jpeg(self.root / relative)

        return ScheduledPublication.objects.create(
            creator=creator,
            publication_key=f"ai:cut17:concurrent:{key}",
            source_path=relative,
            title="CUT17 concurrency",
            content="Concurrent publication acceptance",
            scheduled_for=timezone.now() - timedelta(minutes=1),
            status=ScheduledPublication.STATUS_QUEUED,
        )

    def run_workers(self, publication_ids):
        barrier = Barrier(len(publication_ids))

        def worker(publication_id):
            close_old_connections()

            try:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SET lock_timeout = '10s'"
                    )
                    cursor.execute(
                        "SET statement_timeout = '20s'"
                    )

                barrier.wait(timeout=10)

                call_command(
                    "process_scheduled_publications",
                    source_root=str(self.root),
                    publication_id=publication_id,
                )

            finally:
                connections.close_all()

        with ThreadPoolExecutor(
            max_workers=len(publication_ids)
        ) as executor:
            futures = [
                executor.submit(worker, publication_id)
                for publication_id in publication_ids
            ]

            for future in futures:
                future.result(timeout=40)

    def balance(self, user):
        return BidWallet.objects.get(
            user=user
        ).credits

    def assert_payments(self, count):
        self.assertEqual(
            WalletTransaction.objects.filter(
                transaction_type="autopost_publication"
            ).count(),
            count,
        )

        self.assertEqual(
            AutoPostPublicationBillingReceipt.objects.count(),
            count,
        )

    def test_same_publication_two_workers_one_payment(self):
        publication = self.make_publication(
            self.creator, "duplicate"
        )

        self.run_workers([
            publication.pk,
            publication.pk,
        ])

        publication.refresh_from_db()

        self.assertEqual(
            publication.status,
            ScheduledPublication.STATUS_PUBLISHED,
        )

        self.assertEqual(
            FeedPost.objects.filter(
                user=self.creator
            ).count(),
            1,
        )

        self.assertEqual(self.balance(self.creator), 95)
        self.assertEqual(self.balance(self.platform), 1005)
        self.assert_payments(1)

    def test_same_creator_two_publications_one_release(self):
        first = self.make_publication(
            self.creator, "same-first"
        )

        second = self.make_publication(
            self.creator, "same-second"
        )

        self.run_workers([first.pk, second.pk])

        first.refresh_from_db()
        second.refresh_from_db()

        rows = [first, second]

        published = [
            row for row in rows
            if row.status == ScheduledPublication.STATUS_PUBLISHED
        ]

        queued = [
            row for row in rows
            if row.status == ScheduledPublication.STATUS_QUEUED
        ]

        self.assertEqual(len(published), 1)
        self.assertEqual(len(queued), 1)

        # FIFO must preserve the first submitted publication,
        # regardless of worker startup order.
        self.assertEqual(published[0].pk, first.pk)
        self.assertEqual(queued[0].pk, second.pk)
        self.assertEqual(queued[0].attempt_count, 0)

        # A subsequent processing attempt must enforce cadence.
        call_command(
            "process_scheduled_publications",
            source_root=str(self.root),
            publication_id=second.pk,
        )

        second.refresh_from_db()

        self.assertEqual(
            second.status,
            ScheduledPublication.STATUS_QUEUED,
        )

        self.assertGreaterEqual(
            second.scheduled_for,
            first.published_at + timedelta(hours=24),
        )

        self.assertTrue(
            (self.root / queued[0].source_path).exists()
        )

        self.assertEqual(self.balance(self.creator), 95)
        self.assertEqual(self.balance(self.platform), 1005)
        self.assert_payments(1)

    def test_two_creators_shared_platform_wallet(self):
        first = self.make_publication(
            self.creator, "creator-one"
        )

        second = self.make_publication(
            self.other_creator, "creator-two"
        )

        self.run_workers([first.pk, second.pk])

        first.refresh_from_db()
        second.refresh_from_db()

        for publication in (first, second):
            self.assertEqual(
                publication.status,
                ScheduledPublication.STATUS_PUBLISHED,
            )

        self.assertEqual(self.balance(self.creator), 95)
        self.assertEqual(self.balance(self.other_creator), 95)
        self.assertEqual(self.balance(self.platform), 1010)
        self.assert_payments(2)

        self.assertEqual(
            self.balance(self.creator)
            + self.balance(self.other_creator)
            + self.balance(self.platform),
            1200,
        )
