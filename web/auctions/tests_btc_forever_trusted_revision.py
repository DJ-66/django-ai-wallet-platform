import hashlib
import os
import shutil
import sqlite3
import tempfile

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)

from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
)

from django.test import SimpleTestCase, override_settings

from . import btc_forever_trusted_revision as revision


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_SIGNED_ENDPOINT_APPROVAL_ENABLED=True,
    BTC_FOREVER_TRUSTED_REVISION_ENABLED=True,
)
class TrustedApprovalRevisionTests(SimpleTestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="fanz-trusted-revision-"
        )

        self.addCleanup(self.temp.cleanup)

        self.directory = Path(self.temp.name).resolve()
        self.path = self.directory / "revision.sqlite3"

        self.key = Ed25519PrivateKey.generate()

        self.public_key = self.key.public_key().public_bytes(
            Encoding.Raw,
            PublicFormat.Raw,
        )

        self.floor = Mock(return_value=7)

        self.store = self.new_store()

    def new_store(self, **overrides):
        options = {
            "path": self.path,
            "trusted_public_key": self.public_key,
            "minimum_revision_reader": self.floor,
        }

        options.update(overrides)

        return revision.TrustedApprovalRevisionStore(
            **options
        )

    def sign(
        self,
        target=7,
        previous=0,
        digest=revision.ZERO_DIGEST,
        key=None,
        **changes,
    ):
        value = {
            "schema": 1,
            "purpose": revision.PURPOSE,
            "scope": revision.SCOPE,
            "revision": target,
            "previous_revision": previous,
            "previous_digest": digest,
        }

        value.update(changes)

        document = revision.canonical_transition_bytes(
            value
        )

        signer = self.key if key is None else key

        return {
            "document": document,
            "signature": signer.sign(document),
        }

    def initialize(self):
        self.assertEqual(
            self.store.initialize(**self.sign()),
            7,
        )

        return self.store.read_head()

    def next_transition(self):
        current, digest = self.store.read_head()

        return self.sign(
            target=current + 1,
            previous=current,
            digest=digest,
        )

    def advance(self):
        transition = self.next_transition()

        return self.store.advance(**transition)

    def rejected(self, operation, *args, **kwargs):
        with self.assertRaises(
            revision.TrustedRevisionError
        ) as caught:
            operation(*args, **kwargs)

        self.assertEqual(
            str(caught.exception),
            "Trusted approval revision rejected",
        )

    def fingerprint(self):
        return hashlib.sha256(
            self.path.read_bytes()
        ).hexdigest()

    def test_disabled_before_path_access(self):
        with self.settings(
            BTC_FOREVER_TRUSTED_REVISION_ENABLED=False,
        ):
            with patch.object(
                revision.sqlite3,
                "connect",
            ) as connect:
                self.rejected(self.store.read_revision)
                self.rejected(
                    self.store.initialize,
                    **self.sign(),
                )

                connect.assert_not_called()

        self.floor.assert_not_called()
        self.assertFalse(self.path.exists())

        print("PASS: Trusted revision disabled before storage or trusted floor access")

    def test_missing_state_never_implicitly_initialized(self):
        self.rejected(self.store.read_revision)

        self.assertFalse(self.path.exists())

        print("PASS: Missing trusted revision state never implicitly initialized")

    def test_signed_initial_revision_is_durable_and_private(self):
        self.initialize()

        self.assertEqual(
            self.path.stat().st_mode & 0o777,
            0o600,
        )

        reopened = self.new_store()

        self.assertEqual(
            reopened.read_revision(),
            7,
        )

        print("PASS: Exact signed initial revision survives reopening private storage")

    def test_initial_revision_requires_independent_exact_floor(self):
        for initial in (6, 8):
            with self.subTest(initial=initial):
                self.rejected(
                    self.store.initialize,
                    **self.sign(target=initial),
                )

                self.assertFalse(self.path.exists())

        print("PASS: Initialization requires exact independently trusted revision")

    def test_invalid_initial_signature_cannot_create_state(self):
        rogue = Ed25519PrivateKey.generate()

        self.rejected(
            self.store.initialize,
            **self.sign(key=rogue),
        )

        self.assertFalse(self.path.exists())

        print("PASS: Unauthorized signature cannot initialize trusted revision state")

    def test_existing_state_cannot_be_overwritten_by_initialization(self):
        self.initialize()

        before = self.fingerprint()

        self.rejected(
            self.store.initialize,
            **self.sign(),
        )

        self.assertEqual(
            self.fingerprint(),
            before,
        )

        self.assertEqual(
            self.store.read_revision(),
            7,
        )

        print("PASS: Existing trusted revision journal cannot be reinitialized or overwritten")

    def test_signed_monotonic_advancement_survives_reopen(self):
        self.initialize()

        self.assertEqual(self.advance(), 8)
        self.assertEqual(self.advance(), 9)

        reopened = self.new_store()

        self.assertEqual(
            reopened.read_revision(),
            9,
        )

        print("PASS: Signed monotonic revision advancement survives independent reopening")

    def test_replay_downgrade_skip_and_wrong_parent_rejected(self):
        self.initialize()

        transition = self.next_transition()

        self.store.advance(**transition)

        before = self.fingerprint()
        current, digest = self.store.read_head()

        self.rejected(
            self.store.advance,
            **transition,
        )

        for invalid in (
            self.sign(
                target=7,
                previous=6,
                digest=digest,
            ),
            self.sign(
                target=current + 2,
                previous=current,
                digest=digest,
            ),
            self.sign(
                target=current + 1,
                previous=current,
                digest="a" * 64,
            ),
        ):
            self.rejected(
                self.store.advance,
                **invalid,
            )

        self.assertEqual(self.fingerprint(), before)

        self.assertEqual(
            self.store.read_revision(),
            current,
        )

        print("PASS: Replay downgrade skipped revision and wrong predecessor rejected")

    def test_concurrent_advancement_has_one_durable_winner(self):
        self.initialize()

        transition = self.next_transition()

        gate = Barrier(2)

        def worker():
            store = self.new_store()

            gate.wait(timeout=10)

            try:
                return store.advance(**transition)

            except revision.TrustedRevisionError:
                return "rejected"

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(worker)
            second = executor.submit(worker)

            results = [
                first.result(timeout=20),
                second.result(timeout=20),
            ]

        self.assertEqual(results.count(8), 1)
        self.assertEqual(results.count("rejected"), 1)

        self.assertEqual(
            self.new_store().read_revision(),
            8,
        )

        with sqlite3.connect(self.path) as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM trusted_revision_journal"
            ).fetchone()[0]

        self.assertEqual(count, 2)

        print("PASS: Concurrent revision advancement commits exactly one authorized transition")

    def test_reader_never_modifies_persistent_state(self):
        self.initialize()
        self.advance()

        before = self.fingerprint()

        for _ in range(5):
            self.assertEqual(
                self.store.read_revision(),
                8,
            )

        self.assertEqual(
            self.fingerprint(),
            before,
        )

        print("PASS: Repeated trusted revision reads preserve exact database bytes")

    def test_independent_floor_detects_restored_older_snapshot(self):
        self.initialize()

        backup = self.directory / "older.sqlite3"

        shutil.copy2(self.path, backup)

        self.assertEqual(self.advance(), 8)

        self.floor.return_value = 8

        self.assertEqual(
            self.store.read_revision(),
            8,
        )

        shutil.copy2(backup, self.path)

        self.rejected(self.store.read_revision)

        print("PASS: Independent higher revision floor detects restored older journal snapshot")

    def test_unavailable_floor_fails_closed_without_writes(self):
        self.initialize()

        transition = self.next_transition()
        before = self.fingerprint()

        self.floor.side_effect = RuntimeError(
            "SYNTHETIC-PRIVATE-FLOOR-ERROR"
        )

        self.rejected(self.store.read_revision)

        self.rejected(
            self.store.advance,
            **transition,
        )

        self.assertEqual(self.fingerprint(), before)

        print("PASS: Unavailable independent revision floor blocks reads and advancement")

    def test_tampered_journal_record_rejected_without_repair(self):
        self.initialize()
        self.advance()

        with sqlite3.connect(self.path) as connection:
            connection.execute(
                """
                UPDATE trusted_revision_journal
                SET digest = ?
                WHERE revision = 8
                """,
                ("f" * 64,),
            )

        corrupted = self.fingerprint()

        self.rejected(self.store.read_revision)

        self.assertEqual(
            self.fingerprint(),
            corrupted,
        )

        print("PASS: Tampered signed journal record rejected without automatic repair")

    def test_missing_predecessor_rejected(self):
        self.initialize()
        self.advance()

        with sqlite3.connect(self.path) as connection:
            connection.execute(
                """
                DELETE FROM trusted_revision_journal
                WHERE revision = 7
                """
            )

        self.rejected(self.store.read_revision)

        print("PASS: Broken or incomplete signed revision chain fails closed")

    def test_insecure_file_permissions_and_symlinks_rejected(self):
        self.initialize()

        os.chmod(self.path, 0o644)

        self.rejected(self.store.read_revision)

        os.chmod(self.path, 0o600)

        alias = self.directory / "alias.sqlite3"

        alias.symlink_to(self.path)

        aliased = self.new_store(path=alias)

        self.rejected(aliased.read_revision)

        self.assertEqual(
            self.store.read_revision(),
            7,
        )

        print("PASS: Insecure revision file permissions and symlink paths rejected")

    def test_wrong_public_key_and_corrupt_storage_fail_closed(self):
        self.initialize()

        rogue_key = Ed25519PrivateKey.generate()

        rogue_public = rogue_key.public_key().public_bytes(
            Encoding.Raw,
            PublicFormat.Raw,
        )

        untrusted = self.new_store(
            trusted_public_key=rogue_public,
        )

        self.rejected(untrusted.read_revision)

        self.path.write_bytes(
            b"synthetic-corrupt-revision-store"
        )

        before = self.fingerprint()

        self.rejected(self.store.read_revision)

        self.assertEqual(
            self.fingerprint(),
            before,
        )

        print("PASS: Wrong trusted key and corrupt persistent state fail closed")
