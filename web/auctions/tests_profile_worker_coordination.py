from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection, connections
from django.test import TransactionTestCase

from auctions.management.commands.localize_profiles import (
    Command,
    PROFILE_LOCALIZATION_LOCK_ID,
)


class ProfileWorkerCoordinationTests(TransactionTestCase):

    def setUp(self):
        self.other = connections["default"].copy()
        self.addCleanup(self.other.close)

    def acquire(self, db):
        with db.cursor() as cursor:
            cursor.execute(
                "SELECT pg_try_advisory_lock(%s)",
                [PROFILE_LOCALIZATION_LOCK_ID],
            )
            return cursor.fetchone()[0]

    def release(self, db):
        with db.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_unlock(%s)",
                [PROFILE_LOCALIZATION_LOCK_ID],
            )
            return cursor.fetchone()[0]

    def run_command(self, **kwargs):
        output = StringIO()
        call_command(
            "localize_profiles",
            stdout=output,
            stderr=StringIO(),
            **kwargs,
        )
        return output.getvalue()

    def test_active_worker_prevents_overlap(self):
        self.assertTrue(self.acquire(self.other))

        with patch.object(Command, "run_batch") as batch:
            output = self.run_command()
            batch.assert_not_called()

        self.assertIn(
            "PROFILE_LOCALIZATION_SKIPPED=LOCK_HELD",
            output,
        )

    def test_lock_released_after_success(self):
        with patch.object(Command, "run_batch", return_value=None):
            self.run_command()

        self.assertTrue(self.acquire(self.other))
        self.assertTrue(self.release(self.other))

    def test_lock_released_after_failure(self):
        with patch.object(
            Command,
            "run_batch",
            side_effect=RuntimeError("Synthetic failure"),
        ):
            with self.assertRaises(RuntimeError):
                self.run_command()

        self.assertTrue(self.acquire(self.other))
        self.assertTrue(self.release(self.other))

    def test_batch_runs_without_open_transaction(self):
        def inspect_batch(*args, **kwargs):
            self.assertFalse(connection.in_atomic_block)
            self.assertFalse(self.acquire(self.other))

        with patch.object(
            Command, "run_batch", side_effect=inspect_batch
        ):
            self.run_command()

    def test_status_available_during_active_batch(self):
        self.assertTrue(self.acquire(self.other))

        output = self.run_command(status=True)

        self.assertIn("MODE=STATUS_ONLY", output)

    def test_dry_run_available_during_active_batch(self):
        self.assertTrue(self.acquire(self.other))

        output = self.run_command(dry_run=True)

        self.assertIn("DRY_RUN=1", output)

    def test_closed_session_releases_lock(self):
        self.assertTrue(self.acquire(self.other))
        self.other.close()

        self.assertTrue(self.acquire(connection))
        self.assertTrue(self.release(connection))
