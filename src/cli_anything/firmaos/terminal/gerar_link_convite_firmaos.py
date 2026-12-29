"""Gere ou envie um convite do FirmaOS com um arquivo privado e sua sessão pessoal."""

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

if __package__:
    from .hosted_mcp_access import (
        _read_private_file,
        origin_of,
        private_input,
        private_output,
        read_session,
        request_api,
    )
else:
    from hosted_mcp_access import (
        _read_private_file,
        origin_of,
        private_input,
        private_output,
        read_session,
        request_api,
    )

_APP = "https://app.firmaos.com.br"
_API = "https://api.firmaos.com.br"
_TICKET_LIMIT = 2048
_TEAM_ROLES = {
    "administrator": "Administrador",
    "controller": "Controladoria",
    "lawyer": "Advogado",
    "assistant": "Assistente",
    "viewer": "Leitor",
}
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
_TICKET_PATTERN = re.compile(r"fmos_private_[A-Za-z0-9_-]+={0,2}")
_TEAM_LINK = re.compile(rf"{re.escape(_APP)}/app/convite-escritorio#convite=(?P<token>[A-Za-z0-9_-]{{43}})")
_DELIVERY_STATES = frozenset({
    "queued", "sending", "accepted", "delivered", "bounced", "failed", "suppressed", "expired", "uncertain",
})


def _invitation_path(kind: str, client: UUID | None) -> str:
    if kind == "equipe" and client is None:
        return "/api/v1/office/hosted-invitations/manual-link"
    if kind == "cliente" and client is not None:
        return f"/api/v1/office/clients/{client}/hosted-portal/manual-link"
    raise ValueError("Informe --cliente apenas para convites do Portal do Cliente")


def _preview(data: dict, client: UUID | None) -> dict:
    email, name = data.get("email"), data.get("display_name")
    if (
        not isinstance(email, str)
        or not 1 <= len(email) <= 320
        or not isinstance(name, str)
        or not 1 <= len(name) <= 255
        or client is not None
        and data.get("client_id") != str(client)
    ):
        raise ValueError("O FirmaOS não confirmou os dados do convite preparado")
    result = {"nome": name, "email": email}
    if client is None:
        role = data.get("role")
        if not isinstance(role, str) or role not in _TEAM_ROLES:
            raise ValueError("O FirmaOS não confirmou a função do integrante")
        result["funcao"] = _TEAM_ROLES[role]
    return result


def _confirm(preview: dict, *, action: str = "GERAR") -> None:
    if not sys.stdin.isatty():
        raise ValueError("Use um terminal interativo para conferir e gerar o convite")
    print(json.dumps(preview, ensure_ascii=False, indent=2), file=sys.stderr)
    print(f"Digite {action} para confirmar o convite.", file=sys.stderr)
    try:
        answer = input().strip()
    except EOFError:
        answer = ""
    if answer != action:
        raise ValueError("A operação do convite foi cancelada")


def _private_link(app: str, data: dict, client: UUID | None) -> tuple[str, str]:
    token, expires_at = data.get("token"), data.get("expires_at")
    if not isinstance(token, str) or not _TOKEN_PATTERN.fullmatch(token):
        raise ValueError("O FirmaOS não confirmou o link privado do convite")
    try:
        expiration = datetime.fromisoformat(expires_at)
    except (TypeError, ValueError):
        raise ValueError("O FirmaOS não confirmou a validade do link") from None
    if expiration.utcoffset() is None:
        raise ValueError("O FirmaOS não confirmou a validade do link")
    if client is None:
        try:
            invitation_id = UUID(str(data.get("invitation_id")))
        except ValueError:
            raise ValueError("O FirmaOS não confirmou o identificador do convite") from None
        if invitation_id.int == 0:
            raise ValueError("O FirmaOS não confirmou o identificador do convite")
        return f"{app}/app/convite-escritorio#convite={token}", expires_at
    slug = data.get("slug")
    if (
        data.get("client_id") != str(client)
        or not isinstance(slug, str)
        or not 3 <= len(slug) <= 48
        or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug)
    ):
        raise ValueError("O FirmaOS não confirmou o portal deste cliente")
    return f"{app}/app/escritorio/{slug}/portal#convite={token}", expires_at


def _send_reviewed_team_invitation(args, api: str, app: str) -> dict:
    if api != _API or app != _APP:
        raise ValueError("Use os domínios oficiais do FirmaOS para enviar o convite")
    if args.tipo != "equipe" or args.cliente is not None or args.arquivo_tiquete is not None:
        raise ValueError("Use o perfil equipe e a aprovação MCP para encaminhar o convite existente")
    if args.convite is None or args.approval_id is None:
        raise ValueError("Informe --convite e --approval-id retornados pelo MCP do escritório")
    path = f"/api/v1/office/hosted-invitations/{args.convite}/email/transfer"
    session = read_session(args.arquivo_sessao)
    approval = {"approval_id": str(args.approval_id)}
    preview = request_api(api, f"{path}/preview", session, "POST", approval, office_id=args.office_id, response_limit=8192)
    email, role, expiration = (preview.get(key) for key in ("expected_email", "expected_role", "expected_expires_at"))
    if (
        not isinstance(email, str) or not 1 <= len(email) <= 254 or not email.isprintable()
        or not isinstance(role, str) or role not in _TEAM_ROLES
    ):
        raise ValueError("O FirmaOS não confirmou o destinatário ou a função revisados")
    try:
        expires = datetime.fromisoformat(expiration)
        if expires.utcoffset() is None or expires <= datetime.now(UTC):
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("O convite revisado está vencido ou indisponível") from None
    link = _TEAM_LINK.fullmatch(_read_private_file(args.enviar_link, max_bytes=_TICKET_LIMIT))
    if link is None:
        raise ValueError("O arquivo não contém um link privado de equipe do FirmaOS")
    _confirm({"destinatário": email, "função": _TEAM_ROLES[role], "validade": expiration}, action="ENVIAR")
    result = request_api(
        api, f"{path}/send", session, "POST", {**approval, "token": link["token"]},
        office_id=args.office_id, response_limit=8192,
    )
    status = result.get("status")
    if not isinstance(status, str) or status not in _DELIVERY_STATES:
        raise ValueError("O FirmaOS não confirmou o recibo de envio do convite")
    return {"invitation_id": str(args.convite), "status": status}


def execute(args) -> dict:
    api, app = origin_of(args.api), origin_of(args.app)
    if getattr(args, "enviar_link", None) is not None:
        return _send_reviewed_team_invitation(args, api, app)
    path = _invitation_path(args.tipo, args.cliente)
    ticket = (
        _read_private_file(args.arquivo_tiquete, max_bytes=_TICKET_LIMIT)
        if args.arquivo_tiquete is not None
        else private_input("Reserva do convite emitida pelo MCP", _TICKET_LIMIT)
    )
    if not _TICKET_PATTERN.fullmatch(ticket):
        raise ValueError("Informe a reserva de convite emitida pelo MCP")
    session = read_session(args.arquivo_sessao)
    body = {"setup_ticket": ticket}
    preview = request_api(
        api,
        f"{path}/preview",
        session,
        "POST",
        body,
        office_id=args.office_id,
        response_limit=8192,
    )
    _confirm(_preview(preview, args.cliente))
    with private_output(args.saida) as destination:
        data = request_api(
            api,
            f"{path}/issue",
            session,
            "POST",
            body,
            office_id=args.office_id,
            response_limit=8192,
        )
        link, expiration = _private_link(app, data, args.cliente)
        destination.write((link + "\n").encode("ascii"))
    return {"arquivo": str(args.saida), "expires_at": expiration}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tipo", choices=("equipe", "cliente"))
    parser.add_argument("--office-id", type=UUID, required=True)
    parser.add_argument("--cliente", type=UUID)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--saida", type=Path)
    action.add_argument("--enviar-link", type=Path)
    parser.add_argument("--convite", type=UUID)
    parser.add_argument("--approval-id", type=UUID)
    parser.add_argument("--api", default=_API)
    parser.add_argument("--app", default=_APP)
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
