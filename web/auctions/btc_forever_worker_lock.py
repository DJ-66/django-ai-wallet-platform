"""Dedicated PostgreSQL session lock for commercial execution.

No transaction is held open across provider operations.
No automatic retry, waiting loop, lock stealing or scheduler.

Production requires independently verified direct PostgreSQL
session semantics. Transaction-pooled database connections
are not an approved deployment topology for this lock.
"""

from contextlib import contextmanager

from django.conf import settings
from django.db import connections


LOCK_GATE = "BTC_FOREVER_WORKER_SESSION_LOCK_ENABLED"

# Dedicated two-integer advisory lock namespace.
LOCK_NAMESPACE = 0x46414E5A
LOCK_RESOURCE = 0x42544346


class CommercialBatchLockError(RuntimeError):
    pass


class CommercialBatchBusy(CommercialBatchLockError):
    pass


class CommercialBatchGuard:

    def __init__(self, database, pid):
        self._database = database
        self.pid = pid

    def assert_held(self):
        try:
            if getattr(settings, LOCK_GATE, False) is not True:
                raise CommercialBatchLockError(
                    "Commercial batch lock disabled"
                )

            # Never silently reconnect and reacquire a lost lock.
            if self._database.connection is None:
                raise CommercialBatchLockError(
                    "Commercial batch lock session lost"
                )

            with self._database.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        pg_backend_pid(),
                        EXISTS (
                            SELECT 1
                            FROM pg_locks
                            WHERE locktype = 'advisory'
                              AND pid = pg_backend_pid()
                              AND classid = %s::oid
                              AND objid = %s::oid
                              AND objsubid = 2
                              AND granted
                        )
                    """,
                    [LOCK_NAMESPACE, LOCK_RESOURCE],
                )

                pid, held = cursor.fetchone()

            if pid != self.pid or held is not True:
                raise CommercialBatchLockError(
                    "Commercial batch lock ownership lost"
                )

        except Exception:
            raise CommercialBatchLockError(
                "Commercial batch lock unavailable"
            ) from None


@contextmanager
def commercial_batch_lock():
    """Acquire one nonblocking lock on an independent connection."""

    if getattr(settings, LOCK_GATE, False) is not True:
        raise CommercialBatchLockError(
            "Commercial batch lock disabled"
        )

    primary = connections["default"]

    if (
        primary.vendor != "postgresql"
        or primary.in_atomic_block
    ):
        raise CommercialBatchLockError(
            "Direct PostgreSQL session required"
        )

    database = None
    acquired = False
    guard = None

    try:
        # Separate wrapper and physical session, using the exact
        # configured database rather than discovering alternatives.
        database = primary.copy(alias=primary.alias)

        database.ensure_connection()

        if database.get_autocommit() is not True:
            raise CommercialBatchLockError(
                "Autocommit session required"
            )

        with database.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                    pg_backend_pid(),
                    pg_try_advisory_lock(%s, %s)
                """,
                [LOCK_NAMESPACE, LOCK_RESOURCE],
            )

            pid, acquired = cursor.fetchone()

        if acquired is not True:
            raise CommercialBatchBusy(
                "Commercial execution batch already active"
            )

        guard = CommercialBatchGuard(database, pid)
        guard.assert_held()

    except CommercialBatchBusy:
        if database is not None:
            database.close()

        raise

    except Exception:
        if database is not None:
            database.close()

        raise CommercialBatchLockError(
            "Commercial batch lock unavailable"
        ) from None

    try:
        yield guard

    finally:
        try:
            if acquired:
                # Release only the original physical session's lock.
                if database.connection is None:
                    raise CommercialBatchLockError(
                        "Commercial batch lock session lost"
                    )

                with database.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    current_pid = cursor.fetchone()[0]

                    if current_pid != guard.pid:
                        raise CommercialBatchLockError(
                            "Commercial batch session changed"
                        )

                    cursor.execute(
                        "SELECT pg_advisory_unlock(%s, %s)",
                        [LOCK_NAMESPACE, LOCK_RESOURCE],
                    )

                    if cursor.fetchone()[0] is not True:
                        raise CommercialBatchLockError(
                            "Commercial batch unlock failed"
                        )

        except Exception:
            raise CommercialBatchLockError(
                "Commercial batch lock release not verified"
            ) from None

        finally:
            database.close()
