"""Paid Coin Bakery publication boundary."""

import hashlib
import json

from django.db import transaction

from .coin_bakery_services import (
    CoinBakeryError,
    PRICE_USD,
    PRODUCT_KEY,
    SERVICE_KEY,
    POLICY,
    SUPPLY_BASE_UNITS,
    DECIMALS,
    order_binding,
    valid_bakery_sui_receipt,
)
from .models import CoinBakeryOrder, EconomyAsset, PaymentIntent


def request_digest(payload):
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


@transaction.atomic
def bakery_publication_request(order_id):
    intent_id = CoinBakeryOrder.objects.filter(
        pk=order_id,
    ).values_list("payment_intent_id", flat=True).first()

    if intent_id is None:
        raise CoinBakeryError("Publication has no payment.")

    intent = PaymentIntent.objects.select_for_update().get(pk=intent_id)
    order = CoinBakeryOrder.objects.select_for_update().get(
        pk=order_id, payment_intent=intent,
    )
    asset = EconomyAsset.objects.select_for_update().get(pk=order.asset_id)

    order.asset = asset
    metadata = intent.metadata or {}
    identity = asset.metadata or {}
    method = metadata.get("payment_method")

    if not (
        order.status in {
            CoinBakeryOrder.STATUS_PAID,
            CoinBakeryOrder.STATUS_PUBLISHING,
        }
        and order.paid_at
        and intent.status == "settled"
        and intent.paid_at
        and intent.user_id == order.buyer_id
        and intent.purpose == "platform_service"
        and intent.amount == order.price_usd == PRICE_USD
        and intent.currency == "USD"
        and intent.vending_product is not None
        and intent.vending_product.product_key == PRODUCT_KEY
        and intent.vending_product.fulfillment_type == SERVICE_KEY
        and metadata.get("service") == SERVICE_KEY
        and metadata.get("bakery_order_id") == str(order.pk)
        and metadata.get("binding_sha256") == order.binding_sha256
        and order.binding_sha256 == order_binding(order)
        and asset.founder_account_id is None
        and asset.chain == "sui"
        and asset.status == EconomyAsset.STATUS_DRAFT
        and asset.decimals == DECIMALS
        and asset.genesis_supply_base_units == SUPPLY_BASE_UNITS
        and identity.get("issuance_source") == "bakery"
        and identity.get("issuance_policy") == POLICY
        and identity.get("bakery_order_id") == str(order.pk)
        and identity.get("network") == "mainnet"
        and identity.get("publication_key") == f"bakery-{order.pk.hex}"
        and identity.get("module_name") == f"coin_{order.pk.hex}"
        and identity.get("coin_struct_name") == f"COIN_{order.pk.hex.upper()}"
        and (
            (
                method == "sui"
                and intent.settlement_source == "sui"
                and valid_bakery_sui_receipt(order, intent)
            )
            or (
                method in {"btc", "doge"}
                and intent.settlement_source == "btcpay"
                and bool(intent.btcpay_invoice_id)
            )
        )
    ):
        raise CoinBakeryError("Paid publication binding is invalid.")

    with order.image.open("rb") as artwork:
        digest = hashlib.sha256(artwork.read()).hexdigest()

    if digest != order.image_sha256:
        raise CoinBakeryError("Stored artwork checksum mismatch.")

    payload = {
        "schema": "fanz-bakery-publication-request-v1",
        "order_id": str(order.pk),
        "asset_id": asset.pk,
        "payment_intent_id": intent.pk,
        "binding_sha256": order.binding_sha256,
        "name": asset.name,
        "symbol": asset.symbol,
        "description": order.description,
        "icon_url": order.image_url,
        "image_sha256": order.image_sha256,
        "recipient_address": order.recipient_address,
        "network": "mainnet",
        "chain": "sui",
        "policy": POLICY,
        "decimals": DECIMALS,
        "supply_base_units": str(SUPPLY_BASE_UNITS),
        "publication_key": identity["publication_key"],
        "module_name": identity["module_name"],
        "coin_struct_name": identity["coin_struct_name"],
    }

    return {
        **payload,
        "request_sha256": request_digest(payload),
    }


@transaction.atomic
def bind_bakery_publication_artifact(*, order_id, bundle):
    import base64
    import binascii
    import re

    request = bakery_publication_request(order_id)

    if not isinstance(bundle, dict) or bundle.get("request") != request:
        raise CoinBakeryError("Publication request mismatch.")

    artifact = bundle.get("artifact")
    source = bundle.get("source")
    compiler = bundle.get("compiler")

    if not (
        isinstance(artifact, dict)
        and isinstance(source, str)
        and isinstance(compiler, dict)
        and re.fullmatch(
            r"[0-9a-f]{64}", str(compiler.get("sha256", ""))
        )
        and str(compiler.get("version", "")).startswith("sui ")
    ):
        raise CoinBakeryError("Invalid publication build evidence.")

    for field in (
        "publication_key",
        "chain",
        "network",
        "recipient_address",
        "module_name",
        "coin_struct_name",
    ):
        if artifact.get(field) != request[field]:
            raise CoinBakeryError(f"Artifact mismatch: {field}.")

    if hashlib.sha256(source.encode("utf-8")).hexdigest() != artifact.get(
        "source_sha256"
    ):
        raise CoinBakeryError("Move source checksum mismatch.")

    modules = artifact.get("modules")

    if not isinstance(modules, list) or len(modules) != 1:
        raise CoinBakeryError("Exactly one compiled coin module is required.")

    try:
        bytecode = base64.b64decode(modules[0], validate=True)
    except (TypeError, ValueError, binascii.Error) as exc:
        raise CoinBakeryError("Invalid Move bytecode encoding.") from exc

    if not bytecode or hashlib.sha256(bytecode).hexdigest() != artifact.get(
        "artifact_sha256"
    ):
        raise CoinBakeryError("Move artifact checksum mismatch.")

    if artifact.get("dependency_ids") != [
        "0x" + "0" * 63 + "1",
        "0x" + "0" * 63 + "2",
    ]:
        raise CoinBakeryError("Unexpected Move dependency identities.")

    order = CoinBakeryOrder.objects.select_for_update().get(pk=order_id)
    asset = EconomyAsset.objects.select_for_update().get(pk=order.asset_id)

    metadata = dict(asset.metadata or {})

    binding = {
        "request_sha256": request["request_sha256"],
        "source_sha256": artifact["source_sha256"],
        "artifact_sha256": artifact["artifact_sha256"],
        "compiler_sha256": compiler["sha256"],
        "compiler_version": compiler["version"],
    }

    previous = metadata.get("bakery_publication_artifact")

    if previous is not None and previous != binding:
        raise CoinBakeryError(
            "Publication artifact is already bound and cannot be replaced."
        )

    metadata["bakery_publication_artifact"] = binding
    asset.metadata = metadata
    asset.save(update_fields=["metadata", "updated_at"])

    if order.status == CoinBakeryOrder.STATUS_PAID:
        order.status = CoinBakeryOrder.STATUS_PUBLISHING
        order.save(update_fields=["status", "updated_at"])

    return binding


def advance_bakery_publication(*, order_id, bundle, action):
    """Advance exactly one journaled publication stage."""

    from django.conf import settings
    from django.utils import timezone

    from .sui_adapter import (
        accept_creator_publication,
        get_creator_publication,
        prepare_creator_publication,
        submit_creator_publication,
        reconcile_creator_publication,
        register_creator_currency,
        _request,
    )

    if not getattr(settings, "COIN_BAKERY_PUBLICATION_ENABLED", False):
        raise CoinBakeryError("Bakery publication is disabled.")

    if action not in {
        "accept", "prepare", "submit", "reconcile",
        "register", "metadata",
    }:
        raise CoinBakeryError("Unknown publication stage.")

    approved_compiler = getattr(
        settings, "COIN_BAKERY_COMPILER_SHA256", ""
    )

    if (
        not approved_compiler
        or bundle.get("compiler", {}).get("sha256") != approved_compiler
    ):
        raise CoinBakeryError("Compiler identity is not authorized.")

    binding = bind_bakery_publication_artifact(
        order_id=order_id,
        bundle=bundle,
    )

    artifact = bundle["artifact"]
    key = artifact["publication_key"]

    def checked(response):
        remote = response.get("publication")

        if not isinstance(remote, dict):
            raise CoinBakeryError("Publication journal response is invalid.")

        for field in (
            "publication_key",
            "network",
            "chain",
            "recipient_address",
            "module_name",
            "coin_struct_name",
            "source_sha256",
            "artifact_sha256",
        ):
            if remote.get(field) != artifact[field]:
                raise CoinBakeryError(
                    f"Remote publication binding mismatch: {field}."
                )

        return remote

    if action == "accept":
        return checked(accept_creator_publication(artifact))

    remote = checked(get_creator_publication(key))
    state = remote.get("state")

    if action == "prepare":
        if state != "accepted":
            if state in {"prepared", "submitted", "confirmed"}:
                return remote
            raise CoinBakeryError("Publication preparation needs review.")

        return checked(prepare_creator_publication(key))

    if action == "submit":
        if state in {"submitted", "confirmed"} and remote.get("tx_digest"):
            return remote

        if state != "prepared" or remote.get("tx_digest"):
            raise CoinBakeryError("Publication is not safely prepared.")

        return checked(submit_creator_publication(key))

    if action == "reconcile":
        if state == "confirmed":
            return remote

        if state != "submitted" or not remote.get("tx_digest"):
            raise CoinBakeryError("Publication has no submitted transaction.")

        return checked(reconcile_creator_publication(key))

    if state != "confirmed" or not remote.get("coin_type"):
        raise CoinBakeryError("Publication has no confirmed coin.")

    if action == "register":
        if remote.get("registered_at"):
            return remote

        # Currency registration requires manual recovery if the
        # external response is interrupted. Never blindly retry.
        with transaction.atomic():
            order = CoinBakeryOrder.objects.select_for_update().get(
                pk=order_id
            )
            asset = EconomyAsset.objects.select_for_update().get(
                pk=order.asset_id
            )

            metadata = dict(asset.metadata or {})

            if metadata.get("bakery_publication_artifact") != binding:
                raise CoinBakeryError("Local publication binding changed.")

            if metadata.get("bakery_registration_started_at"):
                raise CoinBakeryError(
                    "Registration was attempted. Reconcile its original "
                    "transaction before another submission."
                )

            metadata["bakery_registration_started_at"] = (
                timezone.now().isoformat()
            )

            asset.metadata = metadata
            asset.save(update_fields=["metadata", "updated_at"])

        return checked(register_creator_currency(key))

    if action == "metadata":
        if remote.get("metadata_cap_object_id"):
            return remote

        return checked(_request(
            "POST",
            f"/v1/creator-publications/{key}/metadata-cap/recover",
            json={},
        ))

    raise CoinBakeryError("Unsupported publication action.")


def complete_bakery_publication(*, order_id, bundle):
    """Mark delivery complete only after independent mainnet verification."""

    import re

    from django.conf import settings
    from django.utils import timezone
    from .sui_adapter import (
        get_creator_publication,
        get_creator_publication_supply,
        _request,
    )

    if not getattr(settings, "COIN_BAKERY_PUBLICATION_ENABLED", False):
        raise CoinBakeryError("Bakery publication is disabled.")

    approved_compiler = getattr(
        settings, "COIN_BAKERY_COMPILER_SHA256", ""
    )

    if (
        not approved_compiler
        or bundle.get("compiler", {}).get("sha256") != approved_compiler
    ):
        raise CoinBakeryError("Compiler identity is not authorized.")

    existing = CoinBakeryOrder.objects.select_related(
        "asset", "payment_intent"
    ).get(pk=order_id)

    if (
        existing.status == CoinBakeryOrder.STATUS_PUBLISHED
        and existing.payment_intent.status == "fulfilled"
        and existing.asset.status == EconomyAsset.STATUS_ACTIVE
        and existing.asset.supply_fixed_at
    ):
        return {
            "status": "published",
            "coin_type": existing.asset.coin_type,
            "changed": False,
        }

    binding = bind_bakery_publication_artifact(
        order_id=order_id, bundle=bundle,
    )

    request = bundle["request"]
    artifact = bundle["artifact"]
    key = request["publication_key"]

    remote = get_creator_publication(key).get("publication")
    supply = get_creator_publication_supply(key).get("supply")

    if not isinstance(remote, dict) or not isinstance(supply, dict):
        raise CoinBakeryError("Incomplete publication proof.")

    for field in (
        "publication_key", "chain", "network",
        "recipient_address", "module_name", "coin_struct_name",
        "source_sha256", "artifact_sha256",
    ):
        if remote.get(field) != artifact[field]:
            raise CoinBakeryError(f"Publication identity mismatch: {field}.")

    if remote.get("state") != "confirmed":
        raise CoinBakeryError("Publication is not confirmed.")

    package_id = str(remote.get("package_id", ""))
    digest = str(remote.get("tx_digest", ""))

    coin_type = (
        package_id + "::" + request["module_name"]
        + "::" + request["coin_struct_name"]
    )

    if (
        not re.fullmatch(r"0x[0-9a-f]{64}", package_id)
        or not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", digest)
        or remote.get("coin_type") != coin_type
    ):
        raise CoinBakeryError("Invalid confirmed coin identity.")

    for field in (
        "metadata_cap_object_id",
        "registered_currency_object_id",
    ):
        if not re.fullmatch(
            r"0x[0-9a-f]{64}", str(remote.get(field, ""))
        ):
            raise CoinBakeryError(f"Invalid registered identity: {field}.")

    if not remote.get("registered_at") or not remote.get("registration_tx_digest"):
        raise CoinBakeryError("Currency registration is incomplete.")

    expected_supply = {
        "publication_key": key,
        "coin_type": coin_type,
        "currency_object_id": remote["registered_currency_object_id"],
        "supply_state": "fixed",
        "decimals": DECIMALS,
        "symbol": request["symbol"],
        "supply_base_units": str(SUPPLY_BASE_UNITS),
    }

    for field, value in expected_supply.items():
        if supply.get(field) != value:
            raise CoinBakeryError(f"Fixed supply proof mismatch: {field}.")

    if (
        supply.get("registered") is not True
        or supply.get("previous_transaction") != remote["registration_tx_digest"]
    ):
        raise CoinBakeryError("Original currency registration proof mismatch.")

    proof = supply.get("bakery_proof")

    if not isinstance(proof, dict):
        raise CoinBakeryError("Independent genesis delivery proof is absent.")

    expected_proof = {
        "network": "mainnet",
        "genesis_tx_digest": digest,
        "recipient_address": request["recipient_address"],
        "genesis_received_base_units": str(SUPPLY_BASE_UNITS),
        "metadata_cap_owner": request["recipient_address"],
        "name": request["name"],
        "description": request["description"],
        "icon_url": request["icon_url"],
    }

    for field, value in expected_proof.items():
        if proof.get(field) != value:
            raise CoinBakeryError(f"Genesis delivery mismatch: {field}.")

    # Seed the off-chain image journal with verified original branding.
    # This request does not submit a blockchain transaction.
    seeded = _request(
        "POST",
        f"/v1/creator-publications/{key}/bakery-genesis",
        json={"icon_url": request["icon_url"]},
    ).get("publication")

    if not (
        isinstance(seeded, dict)
        and seeded.get("publication_key") == key
        and seeded.get("coin_type") == coin_type
        and seeded.get("tx_digest") == digest
        and seeded.get("coin_image_url") == request["icon_url"]
        and seeded.get("coin_image_tx_digest") == digest
        and seeded.get("coin_image_change_count") == 0
    ):
        raise CoinBakeryError("Genesis branding journal mismatch.")

    with transaction.atomic():
        if bakery_publication_request(order_id) != request:
            raise CoinBakeryError("Paid order changed during verification.")

        order = CoinBakeryOrder.objects.select_for_update().get(pk=order_id)
        intent = PaymentIntent.objects.select_for_update().get(
            pk=order.payment_intent_id
        )
        asset = EconomyAsset.objects.select_for_update().get(pk=order.asset_id)

        metadata = dict(asset.metadata or {})

        if metadata.get("bakery_publication_artifact") != binding:
            raise CoinBakeryError("Publication artifact binding changed.")

        if asset.coin_type and asset.coin_type != coin_type:
            raise CoinBakeryError("Existing coin identity conflicts.")

        if asset.genesis_tx_digest and asset.genesis_tx_digest != digest:
            raise CoinBakeryError("Existing genesis transaction conflicts.")

        now = timezone.now()

        metadata.update({
            "package_id": package_id,
            "currency_object_id": remote["registered_currency_object_id"],
            "metadata_cap_object_id": remote["metadata_cap_object_id"],
            "coin_image_url": request["icon_url"],
            "coin_image_change_count": 0,
            "bakery_delivery_proof": expected_proof,
        })

        asset.metadata = metadata
        asset.coin_type = coin_type
        asset.genesis_tx_digest = digest
        asset.supply_fixed_at = now
        asset.status = EconomyAsset.STATUS_ACTIVE

        asset.save(update_fields=[
            "metadata", "coin_type", "genesis_tx_digest",
            "supply_fixed_at", "status", "updated_at",
        ])

        order.status = CoinBakeryOrder.STATUS_PUBLISHED
        order.published_at = now
        order.save(update_fields=["status", "published_at", "updated_at"])

        intent.status = "fulfilled"
        intent.fulfilled_at = now
        intent.save(update_fields=["status", "fulfilled_at", "updated_at"])

    return {
        "status": "published",
        "coin_type": coin_type,
        "changed": True,
    }
