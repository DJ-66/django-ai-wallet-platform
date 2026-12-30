"""Explicit filesystem provisioning for the production transport.

No environment discovery, live provisioning, network access,
scheduler registration, credential logging or gate activation.

The public loader requires independently root-owned trust material.
The trusted caller must supply directory paths and expected ownership.
"""

import base64
import copy
import json
import os
import re
import stat

from contextlib import contextmanager
from pathlib import Path

from .btc_forever_endpoint_policy import ROLES
from .btc_forever_production_transport import (
    MAX_APPROVAL_BYTES,
    ProductionApproval,
    build_production_runtime,
)
from .btc_forever_readonly_runtime import ReadOnlyRuntimeError


MAX_CA_BYTES = 65536
MAX_AUTH_BYTES = 1024
MAX_REVISION = (2 ** 63) - 1

RPC_ROLES = ("publisher", "btc", "doge")

DIRECTORY_MODES = {
    0o500, 0o550, 0o700, 0o750,
}

FILE_MODES = {
    0o400, 0o440, 0o600, 0o640,
}


class ProductionProvisioningError(ReadOnlyRuntimeError):
    """Sanitized secure provisioning rejection."""


def _require(condition):
    if not condition:
        raise ProductionProvisioningError(
            "Production provisioning rejected"
        )


def _identity(info):
    return info.st_dev, info.st_ino


def _fingerprint(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_gid,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _canonical_directory(value):
    raw = os.fspath(value)

    _require(
        type(raw) is str
        and raw.startswith("/")
        and not raw.startswith("//")
        and raw != "/"
        and raw == os.path.normpath(raw)
    )

    return raw


@contextmanager
def _secure_directory(path, owner_uid, owner_gid):
    """Walk absolute paths using directory-relative no-follow opens."""

    raw = _canonical_directory(path)

    _require(
        type(owner_uid) is int
        and owner_uid >= 0
        and type(owner_gid) is int
        and owner_gid >= 0
    )

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    fd = os.open("/", flags)

    try:
        parts = Path(raw).parts[1:]

        for index, component in enumerate(parts):
            next_fd = os.open(
                component,
                flags,
                dir_fd=fd,
            )

            os.close(fd)
            fd = next_fd

            info = os.fstat(fd)
            mode = stat.S_IMODE(info.st_mode)
            final = index == len(parts) - 1

            _require(stat.S_ISDIR(info.st_mode))

            if final:
                _require(
                    info.st_uid == owner_uid
                    and info.st_gid == owner_gid
                    and mode in DIRECTORY_MODES
                )
            else:
                # Ancestors may only be root-owned or owned by
                # the independently expected directory owner.
                _require(info.st_uid in {0, owner_uid})

                if mode & 0o022:
                    # A root-owned sticky directory is acceptable
                    # as an intermediate ancestor, not a trust root.
                    _require(
                        info.st_uid == 0
                        and bool(mode & stat.S_ISVTX)
                    )

        yield fd, _identity(os.fstat(fd))

    finally:
        os.close(fd)


def _read_file(fd, name, owner_uid, owner_gid, max_bytes):
    """Read one bounded regular file without symlink traversal."""

    _require(
        isinstance(name, str)
        and re.fullmatch(r"[A-Za-z0-9_.-]+", name) is not None
        and name not in {".", ".."}
    )

    flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
        | os.O_NONBLOCK
    )

    file_fd = os.open(name, flags, dir_fd=fd)

    try:
        before = os.fstat(file_fd)

        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == owner_uid
            and before.st_gid == owner_gid
            and before.st_nlink == 1
            and stat.S_IMODE(before.st_mode) in FILE_MODES
            and 0 < before.st_size <= max_bytes
        )

        chunks = []
        total = 0

        while True:
            block = os.read(
                file_fd,
                min(65536, max_bytes + 1 - total),
            )

            if not block:
                break

            chunks.append(block)
            total += len(block)

            _require(total <= max_bytes)

        result = b"".join(chunks)

        after = os.fstat(file_fd)

        named = os.stat(
            name,
            dir_fd=fd,
            follow_symlinks=False,
        )

        _require(
            len(result) == before.st_size
            and _fingerprint(before) == _fingerprint(after)
            and _fingerprint(after) == _fingerprint(named)
        )

        return result

    finally:
        os.close(file_fd)


def _require_absent(fd, name):
    try:
        os.stat(
            name,
            dir_fd=fd,
            follow_symlinks=False,
        )
    except FileNotFoundError:
        return

    _require(False)


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        _require(key not in result)
        result[key] = value

    return result


def _reject_constant(value):
    _require(False)


def _decode_bindings(raw):
    result = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_unique_object,
        parse_constant=_reject_constant,
    )

    _require(
        type(result) is dict
        and set(result) == set(ROLES)
    )

    for item in result.values():
        _require(
            type(item) is dict
            and set(item) == {
                "hostname", "ipv4", "port", "scheme"
            }
            and item["scheme"] in {"http", "https"}
        )

    return result


def _decode_revision(raw):
    _require(
        re.fullmatch(
            rb"[1-9][0-9]{0,18}\n?", raw
        ) is not None
    )

    revision = int(raw.strip())

    _require(0 < revision <= MAX_REVISION)

    return revision


def _decode_rpc_auth(raw):
    value = raw.removesuffix(b"\n")

    _require(
        0 < len(value) <= MAX_AUTH_BYTES
        and value.startswith(b"Basic ")
        and all(32 <= char <= 126 for char in value)
    )

    decoded = base64.b64decode(
        value[6:],
        validate=True,
    )

    username, separator, password = decoded.partition(b":")

    _require(
        bool(separator)
        and bool(username)
        and bool(password)
        and all(
            32 <= char <= 126
            for char in decoded
        )
    )

    return value.decode("ascii")


def _trust_snapshot(directory, uid, gid):
    """Read independently provisioned trust, never operator claims."""

    with _secure_directory(directory, uid, gid) as (fd, identity):

        key = _read_file(
            fd, "approval-public-key.raw", uid, gid, 32
        )

        _require(len(key) == 32)

        revision = _decode_revision(
            _read_file(
                fd, "revision.txt", uid, gid, 32
            )
        )

        bindings_raw = _read_file(
            fd, "bindings.json", uid, gid, MAX_APPROVAL_BYTES
        )

        bindings = _decode_bindings(bindings_raw)

        ca_by_role = {}

        for role in ROLES:
            name = role + ".ca.pem"

            if bindings[role]["scheme"] == "https":
                ca_by_role[role] = _read_file(
                    fd,
                    name,
                    uid,
                    gid,
                    MAX_CA_BYTES,
                )
            else:
                _require_absent(fd, name)
                ca_by_role[role] = None

        return {
            "identity": identity,
            "key": key,
            "revision": revision,
            "bindings_raw": bindings_raw,
            "bindings": bindings,
            "ca_by_role": ca_by_role,
        }


def _build_file_provisioned_runtime(
    *,
    trust_directory,
    bundle_directory,
    trust_uid,
    trust_gid,
    bundle_uid,
    bundle_gid,
    timeout_seconds=10,
):
    """Internal ownership-injectable implementation for isolated tests."""

    try:
        trust_path = _canonical_directory(trust_directory)
        bundle_path = _canonical_directory(bundle_directory)

        # Neither provisioning directory may contain the other.
        common = os.path.commonpath([
            trust_path, bundle_path
        ])

        _require(common not in {trust_path, bundle_path})

        trust = _trust_snapshot(
            trust_path,
            trust_uid,
            trust_gid,
        )

        with _secure_directory(
            bundle_path,
            bundle_uid,
            bundle_gid,
        ) as (fd, identity):

            _require(identity != trust["identity"])

            manifest = _read_file(
                fd,
                "approval.json",
                bundle_uid,
                bundle_gid,
                MAX_APPROVAL_BYTES,
            )

            signature = _read_file(
                fd,
                "approval.sig",
                bundle_uid,
                bundle_gid,
                64,
            )

            _require(len(signature) == 64)

            authorizations = {
                role: _decode_rpc_auth(
                    _read_file(
                        fd,
                        role + ".rpc-auth",
                        bundle_uid,
                        bundle_gid,
                        MAX_AUTH_BYTES,
                    )
                )
                for role in RPC_ROLES
            }

        def trusted_revision_reader():
            # Existing clients fail closed when the independently
            # trusted revision, key, binding or CA material changes.
            current = _trust_snapshot(
                trust_path,
                trust_uid,
                trust_gid,
            )

            for name in (
                "identity",
                "key",
                "bindings_raw",
                "ca_by_role",
            ):
                _require(current[name] == trust[name])

            return current["revision"]

        approval = ProductionApproval(
            manifest_bytes=manifest,
            signature=signature,
            trusted_public_key=trust["key"],
            trusted_revision_reader=trusted_revision_reader,
            requested_bindings=copy.deepcopy(
                trust["bindings"]
            ),
        )

        # Validate the signed approval before constructing the
        # runtime. Its transport checks repeat on subsequent calls.
        approval.verify()

        ca_by_role = {
            role: (
                value.decode("ascii")
                if value is not None else None
            )
            for role, value in trust["ca_by_role"].items()
        }

        return build_production_runtime(
            approval=approval,
            rpc_authorizations=authorizations,
            ca_by_role=ca_by_role,
            timeout_seconds=timeout_seconds,
        )

    except Exception:
        # Never propagate a filesystem path, credential, certificate,
        # manifest body, provider identity or underlying exception.
        raise ProductionProvisioningError(
            "Production provisioning rejected"
        ) from None


def build_file_provisioned_runtime(
    *,
    trust_directory,
    bundle_directory,
    trust_gid,
    bundle_uid,
    bundle_gid,
    timeout_seconds=10,
):
    """Public API: independent trust must be root-owned.

    Existing Django BTCPay/SUI credentials remain managed by the
    existing application configuration. This function does not
    discover or print them.

    The caller must explicitly provide all paths and ownership
    expectations. No settings or financial gates are changed.
    """

    return _build_file_provisioned_runtime(
        trust_directory=trust_directory,
        bundle_directory=bundle_directory,
        trust_uid=0,
        trust_gid=trust_gid,
        bundle_uid=bundle_uid,
        bundle_gid=bundle_gid,
        timeout_seconds=timeout_seconds,
    )
