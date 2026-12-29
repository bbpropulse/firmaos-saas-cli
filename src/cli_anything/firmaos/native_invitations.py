"""Private invitation links, validated by the official terminal utilities."""

from datetime import UTC, datetime
from uuid import UUID

import click

from .core.mcp import Failure
from .terminal import gerar_link_convite_firmaos as invitation
from .terminal import gerar_link_titular_firmaos as owner

_OWNER = "/api/v1/platform/offices"
_TEAM = "/api/v1/office/hosted-invitations"
_PORTAL = "/api/v1/office/clients/{client_id}/hosted-portal"
LINKS = {
    owner._PATH + "/issue",
    _OWNER + "/invite",
    _OWNER + "/activations/{activation_id}/renew",
    _TEAM,
    _TEAM + "/manual-link/issue",
    _PORTAL,
    _PORTAL + "/manual-link/issue",
}


def check_ticket(path, body):
    if not path.endswith("/issue"):
        return
    ticket = body.get("setup_ticket") if isinstance(body, dict) else None
    pattern = owner._TICKET if path.startswith(_OWNER) else invitation._TICKET_PATTERN
    if not isinstance(ticket, str) or len(ticket) > 2048 or not pattern.fullmatch(ticket):
        raise click.UsageError(
            "Informe setup_ticket aprovado em --corpo por stdin ou arquivo 0600."
        )


def _data(response):
    if response.headers.get("content-type", "").partition(";")[0].lower() != "application/json":
        raise ValueError
    response.read()
    data = response.json()
    if len(response.content) > 8192 or not isinstance(data, dict):
        raise ValueError
    return data


def review(http, url, body, headers, route):
    """Check the approved ticket against its read-only preview before issuance."""
    client = UUID(route["client_id"]) if "client_id" in route else None
    if not url.endswith("/issue"):
        activation = UUID(route["activation_id"]) if "activation_id" in route else None
        email = body.get("owner_email") if isinstance(body, dict) else None
        return client, email, activation
    response = http.post(url.removesuffix("/issue") + "/preview", json=body, headers=headers)
    if not response.is_success:
        raise Failure(
            f"A prévia do convite foi recusada (HTTP {response.status_code}). Confira a sessão e o ticket.",
            3 if response.status_code in (401, 403) else 4,
        )
    try:
        data = _data(response)
        if owner._PATH in url:
            details, activation = owner._review_details(data)
            return None, details["email"], activation
        invitation._preview(data, client)
        return client, None, None
    except (ValueError, TypeError, RecursionError):
        raise Failure("O servidor não confirmou a prévia. Nenhum convite foi emitido.", 4) from None


def save_link(path, response, expected, target):
    client, email, activation = expected
    try:
        data = _data(response)
        if path.startswith(_OWNER):
            if activation and not email:
                email = data.get("owner_email")
            if not isinstance(email, str) or not email:
                raise ValueError
            link, expires = owner._read_link(data, email.strip(), activation)
        else:
            # The direct Portal endpoint binds the recipient only in its URL.
            # The manual-link endpoint additionally returns the same client ID.
            if path == _PORTAL and "client_id" not in data:
                data["client_id"] = str(client)
            link, expires = invitation._private_link(invitation._APP, data, client)
            if datetime.fromisoformat(expires) <= datetime.now(UTC):
                raise ValueError
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise Failure(
            "O servidor não confirmou um link válido. Confira a situação do convite antes de repetir.",
            4,
        ) from None
    target.write((link + "\n").encode("ascii"))
    return {"expires_at": expires}
