import requests
from django.conf import settings


class SuiAdapterError(RuntimeError):
    pass


class SuiAdapterConflict(SuiAdapterError):
    pass


def _config():
    url = settings.FANZ_SUI_URL
    api_token = settings.FANZ_SUI_API_TOKEN

    missing = [
        name
        for name, value in (
            ("FANZ_SUI_URL", url),
            ("FANZ_SUI_API_TOKEN", api_token),
        )
        if not value
    ]

    if missing:
        raise SuiAdapterError(
            "Missing FANZ Sui configuration: " + ", ".join(missing)
        )

    return url, api_token


def _headers():
    _, api_token = _config()

    return {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _request(method, path, **kwargs):
    url, _ = _config()

    try:
        response = requests.request(
            method,
            f"{url}{path}",
            headers=_headers(),
            timeout=settings.FANZ_SUI_TIMEOUT,
            **kwargs,
        )

        if response.status_code == 409:
            raise SuiAdapterConflict(
                "FANZ Sui rejected conflicting submission data."
            )

        response.raise_for_status()

    except SuiAdapterConflict:
        raise

    except requests.RequestException as exc:
        status = getattr(
            exc.response,
            "status_code",
            None,
        )

        detail = ""

        if exc.response is not None:
            try:
                body = exc.response.json()

                if isinstance(body, dict):
                    detail = str(
                        body.get("error") or ""
                    ).strip()

            except ValueError:
                detail = ""

        if status:
            message = (
                f"FANZ Sui request failed "
                f"with HTTP {status}"
            )

            if detail:
                message += f": {detail}"

            raise SuiAdapterError(
                message
            ) from exc

        raise SuiAdapterError(
            "FANZ Sui request failed"
        ) from exc

    try:
        return response.json()
    except ValueError as exc:
        raise SuiAdapterError(
            "FANZ Sui returned invalid JSON"
        ) from exc


def _delivery_payload(delivery):
    asset = delivery.asset

    if not asset.coin_type:
        raise SuiAdapterError(
            "EconomyAsset has no on-chain coin_type."
        )

    inventory_address = str(
        (asset.metadata or {}).get(
            "inventory_address"
        ) or ""
    ).strip().lower()

    if not inventory_address:
        raise SuiAdapterError(
            "EconomyAsset has no inventory_address."
        )

    return {
        "submission_key": str(delivery.submission_key),
        "chain": asset.chain,
        "coin_type": asset.coin_type,
        "inventory_address": inventory_address,
        "recipient_address": delivery.recipient_address,
        "amount_base_units": str(delivery.amount_base_units),
    }


def accept_delivery(delivery):
    return _request(
        "POST",
        "/v1/deliveries",
        json=_delivery_payload(delivery),
    )


def prepare_delivery(submission_key):
    return _request(
        "POST",
        f"/v1/deliveries/{submission_key}/prepare",
        json={},
    )


def verify_personal_message(
    *,
    message,
    signature,
    expected_address,
):
    return _request(
        "POST",
        "/v1/verify-personal-message",
        json={
            "message": message,
            "signature": signature,
            "expected_address":
                expected_address,
        },
    )


def get_delivery(submission_key):
    return _request(
        "GET",
        f"/v1/deliveries/{submission_key}",
    )


def get_creator_publication(publication_key):
    return _request(
        "GET",
        f"/v1/creator-publications/{publication_key}",
    )
def get_creator_publication_supply(publication_key):
    return _request(
        "GET",
        f"/v1/creator-publications/{publication_key}/supply",
    )


def accept_creator_publication(payload):
    if not isinstance(payload, dict):
        raise SuiAdapterError(
            "Creator publication payload must be an object."
        )

    return _request(
        "POST",
        "/v1/creator-publications",
        json=payload,
    )


def prepare_creator_publication(publication_key):
    return _request(
        "POST",
        (
            f"/v1/creator-publications/"
            f"{publication_key}/prepare"
        ),
        json={},
    )


def submit_creator_publication(publication_key):
    return _request(
        "POST",
        (
            f"/v1/creator-publications/"
            f"{publication_key}/submit"
        ),
        json={},
    )


def reconcile_creator_publication(publication_key):
    return _request(
        "POST",
        (
            f"/v1/creator-publications/"
            f"{publication_key}/reconcile"
        ),
        json={},
    )


def register_creator_currency(publication_key):
    return _request(
        "POST",
        (
            f"/v1/creator-publications/"
            f"{publication_key}/register"
        ),
        json={},
    )


def register_creator_currency(publication_key):
    return _request(
        "POST",
        (
            f"/v1/creator-publications/"
            f"{publication_key}/register"
        ),
        json={},
    )

def get_creator_coin_image_status(
    publication_key,
):
    return _request(
        "GET",
        (
            f"/v1/creator-publications/"
            f"{publication_key}/coin-image"
        ),
    )


def prepare_creator_coin_image_rebrand(
    publication_key,
    *,
    icon_url,
):
    payload = {
        "icon_url":
            str(icon_url).strip(),
    }

    return _request(
        "POST",
        (
            f"/v1/creator-publications/"
            f"{publication_key}/coin-image/prepare"
        ),
        json=payload,
    )


def verify_creator_coin_image_rebrand(
    publication_key,
    *,
    tx_digest,
):
    payload = {
        "tx_digest":
            str(tx_digest).strip(),
    }

    return _request(
        "POST",
        (
            f"/v1/creator-publications/"
            f"{publication_key}/coin-image/verify"
        ),
        json=payload,
    )


def verify_sui_payment(
    *,
    tx_digest,
    recipient_address,
    minimum_amount_mist,
    require_checkpoint=False,
):
    payload = {
        "tx_digest":
            str(tx_digest).strip(),
        "recipient_address":
            str(recipient_address).strip(),
        "minimum_amount_mist":
            str(int(minimum_amount_mist)),
    }

    if require_checkpoint:
        payload["require_checkpoint"] = True

    return _request(
        "POST",
        "/v1/payments/verify",
        json=payload,
    )


def create_sui_starter_grant(
    *,
    submission_key,
    recipient_address,
):
    payload = {
        "submission_key": str(
            submission_key
        ).strip(),
        "recipient_address": str(
            recipient_address
        ).strip().lower(),
    }

    return _request(
        "POST",
        "/v1/mainnet/starter-grants",
        json=payload,
    )


def quote_sui_payment(
    *,
    amount_usd,
):
    payload = {
        "amount_usd": str(
            amount_usd
        ).strip(),
    }

    return _request(
        "POST",
        "/v1/payments/quote",
        json=payload,
    )
