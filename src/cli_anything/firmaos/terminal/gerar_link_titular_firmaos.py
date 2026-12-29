"""Salve ou encaminhe o convite do titular aprovado na Central MCP."""

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

if __package__:
    from .gerar_link_convite_firmaos import _confirm
    from .hosted_mcp_access import (
        _read_private_file,
        private_input,
        private_output,
        read_session,
        request_api,
    )
else:
    from gerar_link_convite_firmaos import _confirm
    from hosted_mcp_access import (
        _read_private_file,
        private_input,
        private_output,
        read_session,
        request_api,
    )

_API = "https://api.firmaos.com.br"
_APP = "https://app.firmaos.com.br"
_PATH = "/api/v1/platform/offices/activation-manual-link"
_TICKET = re.compile(r"fmos_platform_action_[A-Za-z0-9_-]+={0,2}")
_LINK = re.compile(
    rf"{re.escape(_APP)}/auth/ativar-titular#convite=(?P<token>[A-Za-z0-9_-]{{32,128}})(?:&tipo=recovery)?"
)
_INVITE = "convidar_titular_sem_envio"
_RENEW = "renovar_ativacao_sem_envio"
_SEND = "enviar_convite_existente_do_titular"
_LIMIT = 2048


def _review_details(data: dict) -> tuple[dict, UUID | None]:
    operation, body = data.get("operation"), data.get("payload")
    if not isinstance(body, dict) or operation not in {_INVITE, _RENEW}:
        raise ValueError("A Central não confirmou os dados do convite preparado")
    if operation == _INVITE:
        details = {
            "ação": "Convidar titular",
            "email": body.get("owner_email"),
            "titular": body.get("owner_name"),
            "escritório": body.get("office_name"),
            "endereço": body.get("slug"),
        }
        activation_id = None
    else:
        try:
            activation_id = UUID(str(body.get("activation_id")))
        except ValueError:
            raise ValueError("A Central não confirmou o convite a renovar") from None
        details = {
            "ação": "Renovar convite do titular",
            "email": body.get("expected_owner_email"),
            "convite": str(activation_id),
        }
    if not all(isinstance(value, str) and 1 <= len(value) <= 254 and value.isprintable()
               for value in details.values()):
        raise ValueError("A Central não confirmou o titular do escritório")
    return details, activation_id


def _read_link(data: dict, email: str, activation_id: UUID | None) -> tuple[str, str]:
    value, deadline = data.get("activation_url"), data.get("expires_at")
    if (
        not isinstance(value, str)
        or not _LINK.fullmatch(value)
        or data.get("owner_email") != email.lower()
        or (activation_id is not None and data.get("activation_id") != str(activation_id))
        or data.get("state") != "pending"
    ):
        raise ValueError("A Central não confirmou o novo link privado do titular")
    try:
        expiration = datetime.fromisoformat(deadline)
    except (TypeError, ValueError):
        raise ValueError("A Central não confirmou a validade do convite") from None
    if expiration.utcoffset() is None or expiration <= datetime.now(UTC):
        raise ValueError("A Central não confirmou a validade do convite")
    return value, deadline


def _send_existing(path: Path, session: str, request: dict) -> dict:
    delivery_path = f"{_PATH}/delivery"
    review = request_api(_API, f"{delivery_path}/preview", session, "POST", request, response_limit=8192)
    body = review.get("payload")
    if review.get("operation") != _SEND or not isinstance(body, dict):
        raise ValueError("A Central não confirmou o envio do convite existente")
    try:
        email = body["owner_email"]
        expires = datetime.fromisoformat(body["expires_at"])
        activation = UUID(body["activation_id"])
        generation = UUID(body["generation_id"])
        if not isinstance(email, str) or not email or not email.isprintable() or len(email) > 254:
            raise ValueError
        if expires.utcoffset() is None or expires <= datetime.now(UTC):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("A Central não confirmou o destinatário ou a validade do convite") from None
    link = _LINK.fullmatch(_read_private_file(path, max_bytes=_LIMIT))
    if link is None:
        raise ValueError("O arquivo não contém um link privado do titular do FirmaOS")
    _confirm({
        "ação": "Enviar o convite existente por e-mail", "email": email,
        "convite": str(activation), "geração": str(generation), "validade": expires.isoformat(),
    })
    result = request_api(
        _API, f"{delivery_path}/send", session, "POST", {**request, "token": link["token"]},
        response_limit=8192,
    )
    status = result.get("status")
    if status not in (
        "queued", "sending", "accepted", "delivered", "bounced", "failed", "suppressed", "expired", "uncertain",
    ):
        raise ValueError("A Central não confirmou o recibo de envio")
    return {"status": status, "activation_id": str(activation), "generation_id": str(generation)}


def execute(args) -> dict:
    ticket = (
        _read_private_file(args.arquivo_tiquete, max_bytes=_LIMIT)
        if args.arquivo_tiquete is not None
        else private_input("Reserva de emissão devolvida pelo MCP da Central", _LIMIT)
    )
    if not _TICKET.fullmatch(ticket):
        raise ValueError("Informe a reserva de emissão aprovada no MCP da Central")
    session = read_session(args.arquivo_sessao)
    request = {"setup_ticket": ticket}
    if args.enviar_link is not None:
        return _send_existing(args.enviar_link, session, request)
    review = request_api(_API, f"{_PATH}/preview", session, "POST", request, response_limit=8192)
    details, activation_id = _review_details(review)
    _confirm(details)
    with private_output(args.saida) as destination:
        result = request_api(_API, f"{_PATH}/issue", session, "POST", request, response_limit=8192)
        link, expiration = _read_link(result, details["email"], activation_id)
        destination.write((link + "\n").encode("ascii"))
    return {"arquivo": str(args.saida), "expires_at": expiration}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--saida", type=Path)
    action.add_argument("--enviar-link", type=Path)
    parser.add_argument("--arquivo-tiquete", type=Path)
    parser.add_argument("--arquivo-sessao", type=Path)
    try:
        receipt = execute(parser.parse_args())
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
