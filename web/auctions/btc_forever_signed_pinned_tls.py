"""Per-request signed approval boundary for existing pinned TLS lab clients.

The caller supplies signed approval bytes, an independent trusted public
key, and an independent trusted revision reader explicitly.

A previously verified endpoint policy is never cached between requests.
Every request reconstructs its transport after fresh verification.

Successful responses undergo a second approval verification before
being returned to the application.

This is a disconnected qualification boundary, not a production client.
Revocation cannot undo a request already in flight. Exact socket-time
atomic revocation and persistent trusted revision storage are outside
this module's scope.
"""

from django.conf import settings

from . import btc_forever_signed_endpoint_approval as approval

from .btc_forever_pinned_tls_lab import (
    PinnedTLSLabRPCTransport,
    PinnedTLSLabBTCPayTransport,
    PinnedTLSLabSUITransport,
)


class SignedPinnedTLSBoundaryError(ValueError):
    """Sanitized signed transport boundary rejection."""


def reject():
    raise SignedPinnedTLSBoundaryError(
        "Signed pinned TLS lab request rejected"
    )


def require(condition):
    if not condition:
        reject()


def enabled():
    return all(
        getattr(settings, name, False) is True

        for name in (
            "BTC_FOREVER_ENABLED",
            "BTC_FOREVER_READONLY_RUNTIME_ENABLED",
            "BTC_FOREVER_ENDPOINT_POLICY_ENABLED",
            "BTC_FOREVER_SIGNED_ENDPOINT_APPROVAL_ENABLED",
            "BTC_FOREVER_PINNED_TLS_LAB_ENABLED",
            "BTC_FOREVER_DISCONNECTED_TLS_ENABLED",
            "BTC_FOREVER_SIGNED_PINNED_TLS_LAB_ENABLED",
        )
    )


class SignedPinnedTLSLabTransport:
    """Construct a fresh existing read-only client for each request.

    A revision reader is an explicitly injected trusted dependency.
    This module does not discover or persist its source.

    Rotation of the signed manifest or public key requires constructing
    a new instance. No implicit key, endpoint, or transport fallback
    exists.
    """

    def __init__(
        self,
        *,
        role,
        manifest_bytes,
        signature,
        trusted_public_key,
        trusted_revision_reader,
        requested_bindings,
        ca_pem,
        wallet=None,
        store_id=None,
    ):
        require(type(role) is str)
        require(role in approval.ROLES)

        require(type(manifest_bytes) is bytes)
        require(
            0 < len(manifest_bytes)
            <= approval.MAX_MANIFEST_BYTES
        )

        require(type(signature) is bytes)
        require(len(signature) == 64)

        require(type(trusted_public_key) is bytes)
        require(len(trusted_public_key) == 32)

        require(callable(trusted_revision_reader))
        require(type(ca_pem) in (str, bytes))
        require(bool(ca_pem))

        if role == "publisher":
            require(type(wallet) is str)
            require(bool(wallet))
            require(store_id is None)

        elif role == "btcpay":
            require(type(store_id) is str)
            require(bool(store_id))
            require(wallet is None)

        else:
            require(wallet is None)
            require(store_id is None)

        try:
            snapshot = approval.validate_bindings(
                requested_bindings
            )

        except approval.SignedEndpointApprovalError:
            raise SignedPinnedTLSBoundaryError(
                "Signed pinned TLS lab request rejected"
            ) from None

        # Preserve a defensive snapshot of the supplied endpoints.
        self._requested_bindings = tuple(
            (
                name,
                binding["hostname"],
                binding["ipv4"],
                binding["port"],
            )

            for name, binding in sorted(snapshot.items())
        )

        self._role = role
        self._manifest_bytes = manifest_bytes
        self._signature = signature
        self._trusted_public_key = trusted_public_key
        self._trusted_revision_reader = trusted_revision_reader

        self._ca_pem = ca_pem
        self._wallet = wallet
        self._store_id = store_id

    def _bindings(self):
        return {
            role: {
                "hostname": hostname,
                "ipv4": ipv4,
                "port": port,
            }

            for role, hostname, ipv4, port
            in self._requested_bindings
        }

    def _verify(self):
        require(enabled())

        try:
            revision = self._trusted_revision_reader()

            require(type(revision) is int)

            # A trusted source may revoke an approval by returning
            # a different revision or by becoming unavailable.
            policy = approval.verify_signed_endpoint_approval(
                manifest_bytes=self._manifest_bytes,
                signature=self._signature,
                trusted_public_key=self._trusted_public_key,
                expected_revision=revision,
                requested_bindings=self._bindings(),
            )

        except Exception:
            raise SignedPinnedTLSBoundaryError(
                "Signed pinned TLS lab request rejected"
            ) from None

        require(enabled())

        return policy

    def _transport(self, policy):
        role = self._role

        if role == "publisher":
            return PinnedTLSLabRPCTransport(
                endpoint_policy=policy,
                role=role,
                ca_pem=self._ca_pem,
                wallet=self._wallet,
            )

        if role in ("btc", "doge"):
            return PinnedTLSLabRPCTransport(
                endpoint_policy=policy,
                role=role,
                ca_pem=self._ca_pem,
            )

        if role == "btcpay":
            return PinnedTLSLabBTCPayTransport(
                endpoint_policy=policy,
                store_id=self._store_id,
                ca_pem=self._ca_pem,
            )

        if role == "sui":
            return PinnedTLSLabSUITransport(
                endpoint_policy=policy,
                ca_pem=self._ca_pem,
            )

        reject()

    def __call__(self, *args, **kwargs):
        # Never retain a successful policy from another request.
        policy = self._verify()

        transport = self._transport(policy)

        require(enabled())

        # Preserve existing wire-level method allowlists, exact
        # role routing, TLS trust, deadlines, and transport errors.
        # Do not retry exceptions or select another destination.
        result = transport(*args, **kwargs)

        # An already completed response is not returned when its
        # approval expired or was revoked during the operation.
        self._verify()

        return result
