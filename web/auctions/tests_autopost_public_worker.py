import os

from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase


MODULE = (
    "auctions.management.commands.process_public_autopost"
)


class PublicAutoPostWorkerTests(SimpleTestCase):

    def test_worker_disabled_by_default(self):
        output = StringIO()

        with patch.dict(os.environ, {
            "FANZ_AUTOPOST_PUBLIC_WORKER_ENABLED": "",
        }):
            with patch(
                MODULE + ".schedule_public_autoposts"
            ) as schedule:
                with patch(
                    MODULE + ".finalize_one_public_autopost"
                ) as finalize:
                    with patch(
                        MODULE + ".process_next_autopost"
                    ) as process:

                        call_command(
                            "process_public_autopost",
                            stdout=output,
                        )

                        schedule.assert_not_called()
                        finalize.assert_not_called()
                        process.assert_not_called()

        self.assertIn(
            "public_autopost_worker=disabled",
            output.getvalue(),
        )

    def test_enabled_cycle_only_processes_public_reservations(self):
        output = StringIO()

        with patch.dict(os.environ, {
            "FANZ_AUTOPOST_PUBLIC_WORKER_ENABLED": "true",
        }):
            with patch(
                MODULE + ".recover_unavailable_public_media",
                return_value={"abandoned": 0},
            ) as recover:
                with patch(
                    MODULE + ".schedule_public_autoposts",
                    return_value={"reserved": 1},
                ) as schedule:
                    with patch(
                        MODULE + ".finalize_one_public_autopost",
                        return_value={"status": "none"},
                    ) as finalize:
                        with patch(
                            MODULE + ".process_next_autopost",
                            return_value={"status": "ready"},
                        ) as process:

                            call_command(
                                "process_public_autopost",
                                limit=10,
                                stdout=output,
                            )

                            recover.assert_called_once_with(limit=10)
                            schedule.assert_called_once_with(limit=10)
                            finalize.assert_called_once_with()
                            process.assert_called_once_with(
                                billing_mode="pay_per_post"
                            )

        self.assertIn(
            '"public_autopost_worker": "enabled"',
            output.getvalue(),
        )

    def test_worker_rejects_invalid_batch_limit(self):
        with self.assertRaises(CommandError):
            call_command(
                "process_public_autopost",
                limit=101,
                stdout=StringIO(),
            )
