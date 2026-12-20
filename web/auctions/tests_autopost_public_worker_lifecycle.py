import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


class PublicWorkerLifecycleTests(SimpleTestCase):

    def exercise(self, mode):
        script = (
            Path(settings.BASE_DIR)
            / "run_public_autopost_tasks.sh"
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / "events.log"

            python = root / "python"
            python.write_text("""#!/bin/sh
set -eu

printf 'python:%s:%s\\n' "$$" "$*" >> "$EVENT_LOG"

if [ "$TEST_MODE" = "processing" ]; then
    exec /bin/sleep 60
fi

if [ ! -e "$STATE_DIR/failed-once" ]; then
    touch "$STATE_DIR/failed-once"
    exit 7
fi

exit 0
""")

            sleep = root / "sleep"
            sleep.write_text("""#!/bin/sh
set -eu

printf 'sleep:%s:%s\\n' "$$" "$*" >> "$EVENT_LOG"

if [ ! -e "$STATE_DIR/slept-once" ]; then
    touch "$STATE_DIR/slept-once"
    exec /bin/sleep 0.1
fi

exec /bin/sleep 60
""")

            python.chmod(0o700)
            sleep.chmod(0o700)

            env = {
                "PATH": f"{root}:/usr/bin:/bin",
                "EVENT_LOG": str(log),
                "STATE_DIR": str(root),
                "TEST_MODE": mode,
                "FANZ_AUTOPOST_PUBLIC_WORKER_ENABLED": "true",
                "FANZ_AUTOPOST_PUBLIC_POLL_SECONDS": "60",
                "FANZ_AUTOPOST_PUBLIC_BATCH_LIMIT": "20",
            }

            process = subprocess.Popen(
                ["/bin/sh", str(script)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )

            try:
                deadline = time.monotonic() + 10

                expected = 4 if mode == "sleeping" else 1

                while time.monotonic() < deadline:
                    events = (
                        log.read_text().splitlines()
                        if log.exists() else []
                    )

                    if len(events) >= expected:
                        break

                    self.assertIsNone(process.poll())
                    time.sleep(0.05)

                self.assertEqual(len(events), expected)

                child_pid = int(events[-1].split(":")[1])

                process.terminate()

                output, _ = process.communicate(timeout=5)

                self.assertEqual(process.returncode, 0)

                self.assertIn(
                    "public_autopost_worker=stopped",
                    output,
                )

                with self.assertRaises(ProcessLookupError):
                    os.kill(child_pid, 0)

                if mode == "sleeping":
                    self.assertEqual(
                        [event.split(":")[0] for event in events],
                        ["python", "sleep", "python", "sleep"],
                    )

                    self.assertIn(
                        "public_autopost_cycle=failed retry_scheduled=true",
                        output,
                    )

                    self.assertEqual(
                        sum(
                            event.endswith(
                                ":manage.py process_public_autopost --limit 20"
                            )
                            for event in events
                        ),
                        2,
                    )

                print(
                    f"WORKER {mode.upper()} SHUTDOWN: PASS"
                )

            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.communicate(timeout=5)

    def test_retry_sleep_and_clean_shutdown(self):
        self.exercise("sleeping")

    def test_processing_child_stops_cleanly(self):
        self.exercise("processing")
