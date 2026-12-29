"""Crie uma sessão pessoal do FirmaOS para uso local no terminal."""

import argparse
import base64
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import UUID

if __package__:
    from .hosted_mcp_access import (
        _NoRedirect,
        origin_of,
        private_input,
        private_output,
        request_api,
    )
else:
    from hosted_mcp_access import _NoRedirect, origin_of, private_input, private_output, request_api

_SUPABASE_PROJECT = "jbcndxfsmyrmadjvtkqt"
_AUTH = f"https://{_SUPABASE_PROJECT}.supabase.co"
_API = "https://api.firmaos.com.br"
_APP = "https://app.firmaos.com.br"
_AUTH_CONFIG_URL = f"{_APP}/terminal/auth-config.json"
_AUTH_CONFIG_LIMIT = 12 * 1024
_RESPONSE_LIMIT = 64 * 1024
_JWT = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_PUBLISHABLE = re.compile(r"sb_publishable_[A-Za-z0-9_-]{16,160}")
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_OWNER_ACTIVATION = "/api/v1/office/owner-activation"
_OWNER_ENTRY = "/auth/ativar-titular"
_TEAM_INVITATIONS = "/api/v1/office/hosted-invitations"
_TEAM_ENTRY = "/app/convite-escritorio"


class AuthRejected(ValueError):
    def __init__(self, code: str | None):
        super().__init__("A autenticação não foi confirmada. Confira os dados da sua conta.")
        self.code = code


def _claims(value: str) -> dict:
    if not isinstance(value, str) or len(value) > 16_384 or not _JWT.fullmatch(value):
        raise ValueError("O provedor não confirmou uma credencial válida")
    part = value.split(".")[1]
    try:
        payload = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (ValueError, UnicodeDecodeError):
        raise ValueError("O provedor não confirmou uma credencial válida") from None
    if not isinstance(payload, dict):
        raise ValueError("O provedor não confirmou uma credencial válida")
    return payload


def public_key(path: Path) -> str:
    with path.open(encoding="ascii") as file:
        return _validate_public_key(file.read(8193).strip())


def _validate_public_key(key: object, *, hosted_project: bool = False) -> str:
    if isinstance(key, str) and len(key) <= 8192:
        if _PUBLISHABLE.fullmatch(key):
            return key
        if _JWT.fullmatch(key):
            claims = _claims(key)
            if claims.get("role") == "anon" and (not hosted_project or claims.get("ref") == _SUPABASE_PROJECT):
                return key
    raise ValueError("Use somente a chave pública do projeto Supabase do FirmaOS")


def _hosted_public_key() -> str:
    request = Request(_AUTH_CONFIG_URL, headers={"Accept": "application/json"}, method="GET")
    unavailable = "Não foi possível carregar a configuração pública do FirmaOS. Tente novamente ou informe --chave-publica."
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=15) as response:
            content_type = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if response.status != 200 or content_type != "application/json":
                raise ValueError(unavailable)
            raw = response.read(_AUTH_CONFIG_LIMIT + 1)
        if len(raw) > _AUTH_CONFIG_LIMIT:
            raise ValueError(unavailable)
        config = json.loads(raw)
        if (
            not isinstance(config, dict)
            or set(config) != {"schema_version", "supabase_url", "supabase_public_key"}
            or type(config["schema_version"]) is not int
            or config["schema_version"] != 1
            or config["supabase_url"] != _AUTH
        ):
            raise ValueError(unavailable)
        return _validate_public_key(config["supabase_public_key"], hosted_project=True)
    except (OSError, ValueError):
        raise ValueError(unavailable) from None


def _request_auth(
    origin: str, key: str, endpoint: str, body: dict, token: str | None = None, *, method: str = "POST",
) -> dict:
    headers = {"apikey": key, "Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(
        origin + "/auth/v1" + endpoint, json.dumps(body).encode(), headers, method=method,
    )
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=20) as response:
            raw = response.read(_RESPONSE_LIMIT + 1)
    except HTTPError as error:
        try:
            failure = json.loads(error.read(4096))
        except (ValueError, OSError):
            failure = None
        code = failure.get("error_code") if isinstance(failure, dict) else None
        if endpoint.startswith("/recover?") and error.code == 429:
            code = "recovery_rate_limited"
        elif code != "signup_disabled":
            code = None
        raise AuthRejected(code) from None
    except (URLError, TimeoutError):
        raise ValueError("O serviço de autenticação não respondeu") from None
    if len(raw) > _RESPONSE_LIMIT:
        raise ValueError("A resposta de autenticação excedeu o limite")
    parsed = json.loads(raw) if raw else {}
    if not isinstance(parsed, dict):
        raise ValueError("O serviço retornou uma resposta inválida")
    return parsed


def _session(origin: str, response: dict) -> tuple[str, dict, dict]:
    token = response.get("access_token")
    claims = _claims(token)
    user = response.get("user")
    valid = (
        isinstance(user, dict)
        and isinstance(user.get("id"), str)
        and claims.get("sub") == user["id"]
        and claims.get("iss") == origin + "/auth/v1"
        and claims.get("role") == "authenticated"
        and "client_id" not in claims
        and claims.get("is_anonymous") is not True
        and type(claims.get("exp")) is int
        and datetime.now(UTC).timestamp() < claims["exp"] < 4_102_444_800
    )
    if not valid:
        raise ValueError("O provedor não confirmou uma sessão pessoal neste projeto")
    UUID(user["id"])
    return token, claims, user


def _finish_mfa(origin: str, key: str, token: str, claims: dict, user: dict, factor: UUID | None):
    enrolled = [entry for entry in user.get("factors") or [] if entry.get("status") == "verified"]
    if not enrolled or claims.get("aal") == "aal2":
        return token, claims
    totp = [entry for entry in enrolled if entry.get("factor_type") == "totp"]
    selected = (
        next((entry for entry in totp if entry.get("id") == str(factor)), None) if factor else None
    )
    if factor is None and len(totp) == 1:
        selected = totp[0]
    if selected is None:
        identifiers = ", ".join(str(UUID(entry["id"])) for entry in totp)
        hint = (
            f"Escolha --fator-totp entre {identifiers}."
            if identifiers
            else "A conta usa outro tipo de segundo fator."
        )
        raise ValueError(hint)
    path = f"/factors/{UUID(selected['id'])}"
    challenge = _request_auth(origin, key, path + "/challenge", {}, token)
    code = private_input("Código do autenticador", 6)
    if not re.fullmatch(r"[0-9]{6}", code):
        raise ValueError("Informe os seis dígitos do autenticador")
    response = _request_auth(
        origin,
        key,
        path + "/verify",
        {"challenge_id": str(UUID(challenge["id"])), "code": code},
        token,
    )
    verified, updated, confirmed_user = _session(
        origin, response | {"user": response.get("user", user)}
    )
    if updated.get("aal") != "aal2" or confirmed_user["id"] != user["id"]:
        raise ValueError("O segundo fator não foi confirmado para a conta atual")
    return verified, updated


def _portal_invite(app: str, path: str, link: str) -> str:
    parsed = urlsplit(link)
    if f"{parsed.scheme}://{parsed.netloc}" != app or parsed.path != path or parsed.query:
        raise ValueError("O convite não corresponde ao endereço deste Portal")
    fields = parse_qs(parsed.fragment, max_num_fields=1)
    values = fields.get("convite", [])
    if len(values) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{43}", values[0]):
        raise ValueError("O convite do Portal está inválido")
    return values[0]


def _owner_invite(app: str, link: str) -> dict:
    match = re.fullmatch(
        re.escape(app + _OWNER_ENTRY) + r"#convite=([A-Za-z0-9_-]{32,128})(&tipo=recovery)?", link,
    )
    if not match:
        raise ValueError("O link não corresponde ao convite do titular do FirmaOS")
    return {"token_hash": match[1], "type": "recovery" if match[2] else "invite"}


def _team_invite(app: str, link: str) -> str:
    match = re.fullmatch(re.escape(app + _TEAM_ENTRY) + r"#convite=([A-Za-z0-9_-]{43})", link)
    if not match:
        raise ValueError("O link não corresponde ao convite da equipe no FirmaOS")
    return match[1]


def _confirmed_new_password() -> str:
    password = private_input("Nova senha", 1024, strip=False)
    confirmation = private_input("Confirme a nova senha", 1024, strip=False)
    if password != confirmation:
        raise ValueError("As senhas não coincidem")
    if len(password) < 8 or any(not re.search(pattern, password) for pattern in (r"[A-Z]", r"[a-z]", r"[0-9]")):
        raise ValueError("Use pelo menos 8 caracteres, com uma letra maiúscula, uma minúscula e um número")
    return password


def _check_identity(user: dict, email: str, user_id: str | None = None) -> None:
    returned = user.get("email")
    if (
        not isinstance(returned, str) or returned.strip().lower() != email
        or (user_id is not None and user.get("id") != user_id)
    ):
        raise ValueError("A autenticação não corresponde à conta convidada")


def _choose_password(auth: str, key: str, token: str, user: dict, email: str, password: str) -> None:
    updated = _request_auth(auth, key, "/user", {"password": password}, token, method="PUT")
    returned_user = updated.get("user", updated)
    if not isinstance(returned_user, dict):
        raise ValueError("O provedor não confirmou a atualização da própria conta")
    _check_identity(returned_user, email, user["id"])


def _password_session(auth: str, key: str, email: str, password: str, factor, *, user_id=None):
    response = _request_auth(auth, key, "/token?grant_type=password", {"email": email, "password": password})
    token, claims, user = _session(auth, response)
    _check_identity(user, email, user_id)
    token, claims = _finish_mfa(auth, key, token, claims, user, factor)
    if not any(isinstance(method, dict) and method.get("method") == "password" for method in claims.get("amr") or ()):
        raise ValueError("O provedor não confirmou uma sessão autenticada com a senha da conta")
    return token, claims


def _valid_slug(value: object) -> bool:
    return isinstance(value, str) and 3 <= len(value) <= 48 and _SLUG.fullmatch(value) is not None


def _owner_eligibility(api: str, token: str) -> tuple[bool, str | None]:
    status = request_api(api, _OWNER_ACTIVATION, token, "GET")
    eligible, slug = status.get("eligible"), status.get("active_slug")
    if type(eligible) is not bool or "active_slug" not in status or (
        slug is not None and (eligible or not _valid_slug(slug))
    ):
        raise ValueError("O FirmaOS não confirmou o acesso de titular")
    return eligible, slug


def _owner_login(args, auth: str, key: str, api: str, app: str, email: str):
    user_id = None
    if args.aceitar_convite:
        invitation = _owner_invite(app, private_input("Link da Central para ativar o titular", 4096))
        password = _confirmed_new_password()
        verified = _request_auth(auth, key, "/verify", invitation)
        session, invited_claims, account = _session(auth, verified)
        _check_identity(account, email)
        eligible, slug = _owner_eligibility(api, session)
        if not eligible:
            raise ValueError(
                "A ativação já existe. Entre com a senha atual usando --retomar-ativacao."
                if slug else "Esta conta não tem uma ativação de titular disponível"
            )
        session, _ = _finish_mfa(auth, key, session, invited_claims, account, args.fator_totp)
        _choose_password(auth, key, session, account, email, password)
        user_id = account["id"]
    else:
        password = private_input("Senha da conta titular", 1024, strip=False)

    token, claims = _password_session(auth, key, email, password, args.fator_totp, user_id=user_id)
    eligible, slug = _owner_eligibility(api, token)
    if eligible:
        slug = request_api(api, _OWNER_ACTIVATION, token, "POST").get("slug")
    if not _valid_slug(slug):
        raise ValueError("O FirmaOS não confirmou um escritório ativo para este titular")
    return token, claims, {"escritorio": slug}


def _team_login(args, auth: str, key: str, api: str, app: str, email: str):
    invitation = _team_invite(app, private_input("Link recebido da equipe do escritório", 4096))
    user_id = None
    if not args.retomar_ativacao:
        account_status = request_api(
            api, f"{_TEAM_INVITATIONS}/prepare-account", None, "POST", {"email": email, "token": invitation},
        )
        requires_password = account_status.get("requires_password")
        if type(requires_password) is not bool:
            raise ValueError("O FirmaOS não confirmou o primeiro acesso da equipe")
    else:
        requires_password = False
    if requires_password:
        password = _confirmed_new_password()
        recovery = "/recover?" + urlencode({"redirect_to": app + _TEAM_ENTRY})
        try:
            _request_auth(auth, key, recovery, {"email": email})
        except AuthRejected as error:
            if error.code != "recovery_rate_limited":
                raise
            print("O limite de envio foi atingido. Use o último código recebido.", file=sys.stderr)
        code = private_input("Código recebido no e-mail convidado", 8)
        if not re.fullmatch(r"[0-9]{6,8}", code):
            raise ValueError("Confira os dígitos do código recebido")
        verified = _request_auth(auth, key, "/verify", {"email": email, "token": code, "type": "recovery"})
        session, recovered_claims, account = _session(auth, verified)
        _check_identity(account, email)
        session, _ = _finish_mfa(auth, key, session, recovered_claims, account, args.fator_totp)
        _choose_password(auth, key, session, account, email, password)
        user_id = account["id"]
    else:
        password = private_input("Senha da conta de equipe", 1024, strip=False)

    token, claims = _password_session(auth, key, email, password, args.fator_totp, user_id=user_id)
    accepted = request_api(api, f"{_TEAM_INVITATIONS}/accept", token, "POST", {"token": invitation})
    try:
        office_id = UUID(str(accepted.get("office_id")))
    except ValueError:
        raise ValueError("O FirmaOS não confirmou o vínculo com o escritório") from None
    if office_id.int == 0:
        raise ValueError("O FirmaOS não confirmou o vínculo com o escritório")
    return token, claims, {"office_id": str(office_id)}


def _portal_login(args, auth: str, key: str, api: str, app: str, email: str):
    portal_path = f"/app/escritorio/{args.escritorio}/portal"
    redirect = "?" + urlencode({"redirect_to": app + portal_path})
    verification_type = "email"
    try:
        _request_auth(auth, key, "/otp" + redirect, {"email": email, "create_user": False})
    except AuthRejected as error:
        if error.code == "signup_disabled":
            verification_type = "recovery"
            try:
                _request_auth(auth, key, "/recover" + redirect, {"email": email})
            except AuthRejected:
                pass  # Preserve the Portal's identical message for any submitted address.
    code = private_input("Código recebido por e-mail", 8)
    if not re.fullmatch(r"[0-9]{6,8}", code):
        raise ValueError("Confira os dígitos do código recebido")
    response = _request_auth(auth, key, "/verify", {"email": email, "token": code, "type": verification_type})
    token, claims, user = _session(auth, response)
    token, claims = _finish_mfa(auth, key, token, claims, user, args.fator_totp)
    base = f"/api/v1/hosted-client-portal/{args.escritorio}"
    if args.aceitar_convite:
        invite = _portal_invite(app, portal_path, private_input("Link de convite do Portal", 4096))
        request_api(api, base + "/accept", token, "POST", {"token": invite})
    identity = request_api(api, base + "/me", token, "GET")
    slug = identity.get("slug")
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9-]{3,48}", slug) or not identity.get("client_id"):
        raise ValueError("O Portal não confirmou o vínculo ativo da conta")
    return token, claims, {"escritorio": slug}


def _staff_login(args, auth: str, key: str, api: str, email: str):
    password = private_input(f"Senha da conta em {auth}", 1024, strip=False)
    response = _request_auth(auth, key, "/token?grant_type=password", {"email": email, "password": password})
    token, claims, user = _session(auth, response)
    token, claims = _finish_mfa(auth, key, token, claims, user, args.fator_totp)
    profile = request_api(api, "/api/v1/profiles/me", token, "GET")
    if profile.get("id") != user["id"] or profile.get("status") != "active" or profile.get("role") == "office_client":
        raise ValueError("A API não confirmou um perfil ativo de equipe ou da Central")
    return token, claims, {}


def login(args) -> dict:
    auth, api, app = origin_of(args.auth), origin_of(args.api), origin_of(args.app)
    portal = args.perfil == "portal"
    owner = args.perfil == "titular"
    team_invitation = args.perfil == "equipe" and args.aceitar_convite
    if portal and not re.fullmatch(r"[a-z0-9-]{3,48}", args.escritorio or ""):
        raise ValueError("Informe o endereço do escritório para entrar no Portal")
    if not portal and args.escritorio:
        raise ValueError("Informe o endereço do escritório apenas para entrar no Portal")
    if owner and args.aceitar_convite == args.retomar_ativacao:
        raise ValueError("Informe --aceitar-convite ou --retomar-ativacao para o titular")
    if args.retomar_ativacao and not (owner or team_invitation):
        raise ValueError("A retomada é usada por titular ou por equipe com --aceitar-convite")
    official = (auth, api, app) == (_AUTH, _API, _APP)
    if (owner or team_invitation) and not official:
        raise ValueError("Use os endereços oficiais do FirmaOS para ativar o primeiro acesso")
    if args.chave_publica is None and not official:
        raise ValueError("Informe --chave-publica para uma instalação em outros endereços")
    key = _hosted_public_key() if args.chave_publica is None else public_key(args.chave_publica)
    with private_output(args.saida) as handle:
        email = private_input(f"E-mail da conta em {auth}", 254).lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+", email):
            raise ValueError("Informe o e-mail da própria conta")
        if owner:
            token, claims, extra = _owner_login(args, auth, key, api, app, email)
        elif team_invitation:
            token, claims, extra = _team_login(args, auth, key, api, app, email)
        elif portal:
            token, claims, extra = _portal_login(args, auth, key, api, app, email)
        else:
            token, claims, extra = _staff_login(args, auth, key, api, email)
        handle.write(token.encode("ascii") + b"\n")
    return {
        "perfil": args.perfil,
        "arquivo_sessao": str(args.saida),
        "expira_em": datetime.fromtimestamp(claims["exp"], UTC).isoformat(),
        **extra,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("perfil", choices=("equipe", "portal", "titular"))
    parser.add_argument("--chave-publica", type=Path, help="Arquivo opcional para substituir a chave pública obtida no app oficial")
    parser.add_argument("--saida", type=Path, required=True)
    parser.add_argument("--escritorio")
    parser.add_argument("--aceitar-convite", action="store_true")
    parser.add_argument("--retomar-ativacao", action="store_true", help="Entre com a senha já definida e conclua o primeiro acesso")
    parser.add_argument("--fator-totp", type=UUID)
    parser.add_argument("--auth", default=_AUTH)
    parser.add_argument("--api", default=_API)
    parser.add_argument("--app", default=_APP)
    try:
        result = login(parser.parse_args())
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, TypeError, KeyError, AttributeError):
        print("Não foi possível confirmar a sessão ou gravar o arquivo privado.", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
