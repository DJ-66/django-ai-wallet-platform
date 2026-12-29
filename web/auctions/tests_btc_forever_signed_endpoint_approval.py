import copy
import json

from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
)

from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
)

from django.test import SimpleTestCase, override_settings

from . import btc_forever_signed_endpoint_approval as approval

from .btc_forever_endpoint_policy import ReadOnlyEndpointPolicy


NOW = 1800000000


@override_settings(
    BTC_FOREVER_ENABLED=True,
    BTC_FOREVER_SIGNED_ENDPOINT_APPROVAL_ENABLED=True,
    BTC_FOREVER_ENDPOINT_POLICY_ENABLED=True,
    BTC_FOREVER_READONLY_RUNTIME_ENABLED=True,
)
class SignedEndpointApprovalTests(SimpleTestCase):

    def setUp(self):
        # Ephemeral qualification-only signing keys.
        self.key = Ed25519PrivateKey.generate()

        self.public_key = (
            self.key.public_key().public_bytes(
                Encoding.Raw,
                PublicFormat.Raw,
            )
        )

        self.bindings = {
            role: {
                "hostname": f"{role}.approval.synthetic.invalid",
                "ipv4": f"10.253.240.{index}",
                "port": 18440 + index,
            }

            for index, role in enumerate(
                sorted(approval.ROLES),
                start=1,
            )
        }

        self.manifest = {
            "schema": 1,
            "purpose": approval.PURPOSE,
            "scope": approval.SCOPE,
            "revision": 7,
            "valid_from": NOW - 60,
            "expires_at": NOW + 3600,
            "bindings": copy.deepcopy(self.bindings),
        }

        clock = patch.object(
            approval.time,
            "time",
            return_value=NOW,
        )

        clock.start()
        self.addCleanup(clock.stop)

    def signed(self, value=None, raw=None, key=None):
        if raw is None:
            raw = approval.canonical_manifest_bytes(
                self.manifest if value is None else value
            )

        signing_key = self.key if key is None else key

        return raw, signing_key.sign(raw)

    def verify(self, value=None, raw=None, key=None, **kwargs):
        document, signature = self.signed(
            value=value,
            raw=raw,
            key=key,
        )

        options = {
            "manifest_bytes": document,
            "signature": signature,
            "trusted_public_key": self.public_key,
            "expected_revision": 7,
            "requested_bindings": self.bindings,
        }

        options.update(kwargs)

        return approval.verify_signed_endpoint_approval(
            **options
        )

    def rejected(self, **kwargs):
        with self.assertRaises(
            approval.SignedEndpointApprovalError
        ) as caught:

            self.verify(**kwargs)

        self.assertEqual(
            str(caught.exception),
            "Signed endpoint approval rejected",
        )

    def test_valid_independent_signature_and_exact_bindings(self):
        policy = self.verify()

        self.assertIs(type(policy), ReadOnlyEndpointPolicy)

        for role, binding in self.bindings.items():
            actual = policy.resolve(role)

            self.assertEqual(actual.role, role)
            self.assertEqual(
                actual.hostname,
                binding["hostname"],
            )
            self.assertEqual(actual.ipv4, binding["ipv4"])
            self.assertEqual(actual.port, binding["port"])

        print("PASS: Independent Ed25519 approval authenticates all five exact lab bindings")

    @override_settings(
        BTC_FOREVER_SIGNED_ENDPOINT_APPROVAL_ENABLED=False,
    )
    def test_disabled_before_signature_verification(self):
        with patch.object(
            approval,
            "Ed25519PublicKey",
        ) as verifier:

            self.rejected()
            verifier.from_public_bytes.assert_not_called()

        print("PASS: Signed approval disabled before cryptographic verification")

    def test_wrong_trusted_key_rejected(self):
        other = Ed25519PrivateKey.generate()

        self.rejected(key=other)

        print("PASS: Untrusted signature issuer rejected")

    def test_tampered_signed_document_rejected(self):
        raw, signature = self.signed()

        changed = copy.deepcopy(self.manifest)
        changed["revision"] = 8

        self.rejected(
            value=changed,
            signature=signature,
            expected_revision=8,
        )

        print("PASS: Signed manifest modification invalidates signature")

    def test_signature_and_public_key_shapes_are_exact(self):
        for value in (
            b"",
            b"x" * 63,
            b"x" * 65,
            "not-signature-bytes",
        ):
            with self.subTest(signature_type=type(value).__name__):
                self.rejected(signature=value)

        for value in (
            b"",
            b"x" * 31,
            b"x" * 33,
            "not-key-bytes",
        ):
            with self.subTest(key_type=type(value).__name__):
                self.rejected(trusted_public_key=value)

        print("PASS: Exact Ed25519 public-key and signature formats required")

    def test_noncanonical_signed_json_rejected(self):
        raw = json.dumps(
            self.manifest,
            indent=2,
        ).encode("ascii")

        self.rejected(raw=raw)

        print("PASS: Noncanonical signed JSON rejected")

    def test_duplicate_signed_json_keys_rejected(self):
        raw = approval.canonical_manifest_bytes(self.manifest)

        raw = b'{"schema":1,' + raw[1:]

        self.rejected(raw=raw)

        print("PASS: Duplicate signed manifest keys rejected")

    def test_unknown_metadata_and_credential_fields_rejected(self):
        for field in (
            "password",
            "api_key",
            "authorization",
            "private_key",
            "trusted_public_key",
            "verify_tls",
        ):
            with self.subTest(field=field):
                changed = copy.deepcopy(self.manifest)
                changed[field] = "synthetic-secret-value"

                self.rejected(value=changed)

        print("PASS: Credentials and self-supplied trust excluded from signed manifests")

    def test_wrong_schema_purpose_and_scope_rejected(self):
        for field, value in (
            ("schema", 2),
            ("schema", True),
            ("purpose", "different-purpose"),
            ("scope", "production"),
        ):
            with self.subTest(field=field, value=value):
                changed = copy.deepcopy(self.manifest)
                changed[field] = value

                self.rejected(value=changed)

        print("PASS: Approval cannot be reused for another purpose or production scope")

    def test_exact_independent_revision_prevents_rollback(self):
        for revision in (6, 8, True, 0, "7"):
            with self.subTest(revision=revision):
                self.rejected(expected_revision=revision)

        changed = copy.deepcopy(self.manifest)
        changed["revision"] = True

        self.rejected(
            value=changed,
            expected_revision=1,
        )

        print("PASS: Signed approval requires exact independently trusted revision")

    def test_expired_approval_rejected(self):
        changed = copy.deepcopy(self.manifest)
        changed["expires_at"] = NOW

        self.rejected(value=changed)

        print("PASS: Expired signed approval rejected")

    def test_not_yet_valid_approval_rejected(self):
        changed = copy.deepcopy(self.manifest)
        changed["valid_from"] = NOW + 1

        self.rejected(value=changed)

        print("PASS: Future-dated approval rejected")

    def test_approval_validity_is_bounded(self):
        for start, end in (
            (NOW - 1, NOW + 86400),
            (NOW, NOW),
            (NOW + 1, NOW),
            (True, NOW + 10),
            (NOW - 1, float(NOW + 10)),
        ):
            with self.subTest(start=start, end=end):
                changed = copy.deepcopy(self.manifest)

                changed["valid_from"] = start
                changed["expires_at"] = end

                self.rejected(value=changed)

        print("PASS: Exact integer timestamps and bounded validity required")

    def test_approval_expiry_rechecked_on_every_verification(self):
        self.verify()

        with patch.object(
            approval.time,
            "time",
            return_value=self.manifest["expires_at"],
        ):
            self.rejected()

        print("PASS: Fresh approval verification rejects subsequently expired manifest")

    def test_requested_endpoint_change_requires_new_signed_approval(self):
        for field, value in (
            ("hostname", "other.synthetic.invalid"),
            ("ipv4", "10.253.240.200"),
            ("port", 19443),
        ):
            with self.subTest(field=field):
                requested = copy.deepcopy(self.bindings)
                requested["publisher"][field] = value

                self.rejected(requested_bindings=requested)

        print("PASS: Changed requested destination requires independent signed approval")

    def test_missing_and_unexpected_roles_rejected(self):
        for role in sorted(approval.ROLES):
            changed = copy.deepcopy(self.manifest)
            del changed["bindings"][role]

            self.rejected(
                value=changed,
                requested_bindings=changed["bindings"],
            )

        changed = copy.deepcopy(self.manifest)

        changed["bindings"]["fallback"] = copy.deepcopy(
            self.bindings["publisher"]
        )

        self.rejected(
            value=changed,
            requested_bindings=changed["bindings"],
        )

        print("PASS: Exact five approved roles required without fallback")

    def test_non_lab_destination_rejected_even_when_signed(self):
        for address in (
            "127.0.0.1",
            "169.254.169.254",
            "192.168.20.10",
            "192.0.2.10",
            "203.0.113.10",
            "10.254.1.10",
        ):
            with self.subTest(address=address):
                changed = copy.deepcopy(self.manifest)

                changed["bindings"]["publisher"]["ipv4"] = address

                self.rejected(
                    value=changed,
                    requested_bindings=changed["bindings"],
                )

        print("PASS: Signed approval cannot authorize non-lab destinations")

    def test_existing_endpoint_policy_remains_authoritative(self):
        changed = copy.deepcopy(self.manifest)

        changed["bindings"]["btc"] = copy.deepcopy(
            changed["bindings"]["publisher"]
        )

        self.rejected(
            value=changed,
            requested_bindings=changed["bindings"],
        )

        changed = copy.deepcopy(self.manifest)

        changed["bindings"]["publisher"]["hostname"] = (
            "https://invalid.synthetic.invalid/path"
        )

        self.rejected(
            value=changed,
            requested_bindings=changed["bindings"],
        )

        print("PASS: Signature does not bypass existing endpoint security policy")

    def test_approval_is_offline_and_does_not_discover_credentials(self):
        with (
            patch("socket.socket") as socket_factory,
            patch("socket.getaddrinfo") as dns,
            patch("builtins.open") as open_file,
        ):
            self.verify()

            socket_factory.assert_not_called()
            dns.assert_not_called()
            open_file.assert_not_called()

        print("PASS: Approval verification performs no socket DNS or credential file access")

    def test_oversized_malformed_and_ambiguous_documents_rejected(self):
        for raw in (
            b"",
            b"x" * (approval.MAX_MANIFEST_BYTES + 1),
            b"[]",
            b"null",
            b'{"schema":NaN}',
            b'{"schema":Infinity}',
            b"\xff",
            b'{"schema":1}trailing',
        ):
            with self.subTest(length=len(raw)):
                self.rejected(raw=raw)

        print("PASS: Oversized malformed and ambiguous signed documents rejected")

    def test_approval_errors_never_expose_supplied_private_values(self):
        changed = copy.deepcopy(self.manifest)

        changed["bindings"]["publisher"]["authorization"] = (
            "SYNTHETIC-INJECTED-PRIVATE-VALUE"
        )

        self.rejected(
            value=changed,
            requested_bindings=changed["bindings"],
        )

        print("PASS: Signed approval errors contain no supplied private values")

    def test_returned_policy_preserves_defensive_snapshot(self):
        policy = self.verify()

        original = self.bindings["publisher"]["ipv4"]

        self.bindings["publisher"]["ipv4"] = "10.253.240.250"

        self.assertEqual(
            policy.resolve("publisher").ipv4,
            original,
        )

        print("PASS: Verified policy preserves immutable approved endpoint snapshot")
