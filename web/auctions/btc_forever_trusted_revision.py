"""Independent persistent signed revision journal for lab qualification.

The journal uses a private, explicitly supplied SQLite file separate
from the application's financial PostgreSQL database.

Every state transition requires an independently supplied Ed25519
signature. Initialization is explicit. Advancement is serialized
with BEGIN IMMEDIATE and committed before success is reported.

Readers never create, repair, or update a journal.

A caller must supply an independent minimum-revision reader. This
module does not persist that external floor or guarantee protection
against restoration of an entire journal together with its trust
anchor. Privileged filesystem replacement and clock trust remain
deployment concerns.

No production provisioning, endpoint activation, credential discovery,
financial mutation, or automatic scheduler is implemented here.
"""

import hashlib
import json
import os
import re
import sqlite3
import stat

from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PublicKey,
)

from django.conf import settings


class TrustedRevisionError(ValueError):
    """Sanitized trusted revision state rejection."""


PURPOSE = "fanz-btc-forever-trusted-revision-v1"
SCOPE = "disconnected-lab"

ZERO_DIGEST = "0" * 64
MAX_REVISION = 2**63 - 1
MAX_RECORDS = 4096
MAX_DOCUMENT_BYTES = 4096

FIELDS = {
    "schema",
    "purpose",
    "scope",
    "revision",
    "previous_revision",
    "previous_digest",
}


def reject():
    raise TrustedRevisionError(
        "Trusted approval revision rejected"
    )


def require(condition):
    if not condition:
        reject()


def enabled():
    return all(
        getattr(settings, name, False) is True

        for name in (
            "BTC_FOREVER_ENABLED",
            "BTC_FOREVER_SIGNED_ENDPOINT_APPROVAL_ENABLED",
            "BTC_FOREVER_TRUSTED_REVISION_ENABLED",
        )
    )


def canonical_transition_bytes(document):
    try:
        return json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")

    except (
        ValueError,
        TypeError,
        UnicodeError,
        RecursionError,
    ):
        reject()


def unique_object(pairs):
    result = {}

    for key, value in pairs:
        require(key not in result)
        result[key] = value

    return result


def reject_constant(_value):
    reject()


def transition_digest(document, signature):
    return hashlib.sha256(
        b"FANZ-TRUSTED-REVISION-V1\0"
        + len(document).to_bytes(4, "big")
        + document
        + signature
    ).hexdigest()


class TrustedApprovalRevisionStore:

    def __init__(
        self,
        *,
        path,
        trusted_public_key,
        minimum_revision_reader,
    ):
        require(type(trusted_public_key) is bytes)
        require(len(trusted_public_key) == 32)

        require(callable(minimum_revision_reader))

        require(isinstance(path, (str, Path)))

        candidate = Path(path)

        require(candidate.is_absolute())

        self._path = candidate
        self._public_key = trusted_public_key
        self._minimum_revision_reader = minimum_revision_reader

    def _floor(self):
        try:
            result = self._minimum_revision_reader()

        except Exception:
            raise TrustedRevisionError(
                "Trusted approval revision rejected"
            ) from None

        require(type(result) is int)
        require(1 <= result <= MAX_REVISION)

        return result

    def _verify_transition(self, raw, signature):
        require(type(raw) is bytes)
        require(0 < len(raw) <= MAX_DOCUMENT_BYTES)

        require(type(signature) is bytes)
        require(len(signature) == 64)

        public_key = Ed25519PublicKey.from_public_bytes(
            self._public_key
        )

        public_key.verify(signature, raw)

        document = json.loads(
            raw.decode("ascii"),
            object_pairs_hook=unique_object,
            parse_constant=reject_constant,
        )

        require(type(document) is dict)
        require(set(document) == FIELDS)
        require(canonical_transition_bytes(document) == raw)

        require(type(document["schema"]) is int)
        require(document["schema"] == 1)

        require(document["purpose"] == PURPOSE)
        require(document["scope"] == SCOPE)

        revision = document["revision"]
        previous_revision = document["previous_revision"]
        previous_digest = document["previous_digest"]

        require(type(revision) is int)
        require(type(previous_revision) is int)

        require(1 <= revision <= MAX_REVISION)
        require(0 <= previous_revision < revision)

        require(type(previous_digest) is str)
        require(
            re.fullmatch(
                r"[0-9a-f]{64}",
                previous_digest,
            ) is not None
        )

        return document

    def _check_path(self, *, existing):
        require(
            self._path.resolve() == self._path
        )

        parent = self._path.parent.stat()

        require(stat.S_ISDIR(parent.st_mode))
        require(parent.st_uid == os.getuid())
        require(parent.st_mode & 0o077 == 0)

        if existing:
            file_stat = self._path.lstat()

            require(stat.S_ISREG(file_stat.st_mode))
            require(file_stat.st_uid == os.getuid())
            require(file_stat.st_mode & 0o077 == 0)
            require(file_stat.st_nlink == 1)

    def _connect(self, *, readonly):
        self._check_path(existing=True)

        mode = "ro" if readonly else "rw"

        connection = sqlite3.connect(
            self._path.as_uri() + "?mode=" + mode,
            uri=True,
            timeout=5,
            isolation_level=None,
        )

        try:
            if readonly:
                connection.execute("PRAGMA query_only=ON")

            else:
                connection.execute("PRAGMA synchronous=FULL")

                require(
                    connection.execute(
                        "PRAGMA synchronous"
                    ).fetchone()[0] == 2
                )

            return connection

        except BaseException:
            connection.close()
            raise

    def _audit(self, connection):
        rows = connection.execute(
            """
            SELECT revision, document, signature, digest
            FROM trusted_revision_journal
            ORDER BY revision
            LIMIT ?
            """,
            (MAX_RECORDS + 1,),
        ).fetchall()

        require(1 <= len(rows) <= MAX_RECORDS)

        previous_revision = 0
        previous_digest = ZERO_DIGEST

        for revision, raw, signature, digest in rows:
            transition = self._verify_transition(
                raw,
                signature,
            )

            require(revision == transition["revision"])

            require(
                transition["previous_revision"]
                == previous_revision
            )

            require(
                transition["previous_digest"]
                == previous_digest
            )

            require(
                digest == transition_digest(raw, signature)
            )

            if previous_revision != 0:
                require(revision == previous_revision + 1)

            previous_revision = revision
            previous_digest = digest

        return previous_revision, previous_digest, len(rows)

    def initialize(self, *, document, signature):
        """Create a new journal only through signed authorization."""

        require(enabled())

        connection = None

        try:
            transition = self._verify_transition(
                document,
                signature,
            )

            require(transition["previous_revision"] == 0)
            require(
                transition["previous_digest"] == ZERO_DIGEST
            )

            revision = transition["revision"]

            # Initialization must match the independently trusted
            # initial revision, not merely exceed it.
            require(revision == self._floor())

            self._check_path(existing=False)

            require(enabled())

            fd = os.open(
                self._path,
                os.O_CREAT
                | os.O_EXCL
                | os.O_WRONLY
                | os.O_NOFOLLOW,
                0o600,
            )

            os.close(fd)

            connection = self._connect(readonly=False)

            connection.execute("BEGIN IMMEDIATE")

            connection.execute(
                """
                CREATE TABLE trusted_revision_journal (
                    revision INTEGER PRIMARY KEY
                        CHECK(revision > 0),
                    document BLOB NOT NULL,
                    signature BLOB NOT NULL,
                    digest TEXT NOT NULL UNIQUE
                )
                """
            )

            connection.execute(
                """
                INSERT INTO trusted_revision_journal
                    (revision, document, signature, digest)
                VALUES (?, ?, ?, ?)
                """,
                (
                    revision,
                    document,
                    signature,
                    transition_digest(
                        document,
                        signature,
                    ),
                ),
            )

            require(enabled())
            require(revision >= self._floor())

            connection.commit()

            # Synchronize creation of the directory entry as well
            # as the SQLite journal's committed contents.
            directory_fd = os.open(
                self._path.parent,
                os.O_RDONLY
                | os.O_DIRECTORY
                | os.O_NOFOLLOW,
            )

            try:
                os.fsync(directory_fd)

            finally:
                os.close(directory_fd)

            return revision

        except Exception:
            if connection is not None:
                connection.rollback()

            # Never delete or overwrite a partially created journal.
            raise TrustedRevisionError(
                "Trusted approval revision rejected"
            ) from None

        finally:
            if connection is not None:
                connection.close()

    def advance(self, *, document, signature):
        """Append one independently signed monotonic transition."""

        require(enabled())

        connection = None

        try:
            transition = self._verify_transition(
                document,
                signature,
            )

            connection = self._connect(readonly=False)

            connection.execute("BEGIN IMMEDIATE")

            revision, digest, count = self._audit(connection)

            require(revision >= self._floor())
            require(count < MAX_RECORDS)

            require(
                transition["previous_revision"] == revision
            )

            require(
                transition["previous_digest"] == digest
            )

            require(
                transition["revision"] == revision + 1
            )

            connection.execute(
                """
                INSERT INTO trusted_revision_journal
                    (revision, document, signature, digest)
                VALUES (?, ?, ?, ?)
                """,
                (
                    transition["revision"],
                    document,
                    signature,
                    transition_digest(
                        document,
                        signature,
                    ),
                ),
            )

            require(enabled())

            require(
                transition["revision"] >= self._floor()
            )

            connection.commit()

            return transition["revision"]

        except Exception:
            if connection is not None:
                connection.rollback()

            raise TrustedRevisionError(
                "Trusted approval revision rejected"
            ) from None

        finally:
            if connection is not None:
                connection.close()

    def read_head(self):
        """Read and validate the complete signed journal without writes."""

        require(enabled())

        connection = None

        try:
            connection = self._connect(readonly=True)

            connection.execute("BEGIN")

            revision, digest, _ = self._audit(connection)

            require(enabled())
            require(revision >= self._floor())

            connection.commit()

            return revision, digest

        except Exception:
            if connection is not None:
                connection.rollback()

            raise TrustedRevisionError(
                "Trusted approval revision rejected"
            ) from None

        finally:
            if connection is not None:
                connection.close()

    def read_revision(self):
        """Explicit callable suitable for the existing signed boundary."""

        revision, _ = self.read_head()

        return revision
