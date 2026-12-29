"""Public FirmaOS OAuth client for an office MCP connection.

The API grants the scope chosen on the consent screen, possibly narrower than
the request. Persist that choice and never widen it during a refresh.
"""

import base64
import re
import secrets
import time
from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import urlencode, urlsplit
from uuid import UUID

import httpx

from .auth_callback import browser_consent
from .auth_store import AuthError, SessionStore

DEFAULT_ENDPOINT = "https://api.firmaos.com.br/mcp"
SCOPES = {
    "perfil": "mcp:read mcp:operate",
    "consulta": "mcp:read",
    "edicao": "mcp:read mcp:write",
    "gestao": "mcp:read mcp:write mcp:manage",
}
_PREFIX = {"perfil": "oot", "consulta": "oat", "edicao": "owt", "gestao": "omt"}
_RELOGIN = "A autorização expirou ou foi recusada. Faça login novamente."


def _issuer_for(endpoint: str) -> str:
    try:
        parsed = urlsplit(endpoint)
        valid = (
            (
                parsed.scheme == "https"
                or (parsed.scheme == "http" and parsed.hostname == "127.0.0.1")
            )
            and parsed.hostname
            and not parsed.username
            and "@" not in parsed.netloc
            and parsed.port != 0
            and endpoint.isascii()
            and not re.search(r"[\\\s\x00-\x1f\x7f]", endpoint)
            and endpoint == f"{parsed.scheme}://{parsed.netloc}/mcp"
        )
    except ValueError:
        valid = False
    if not valid:
        raise AuthError("Use o endereço HTTPS do MCP do escritório terminado em /mcp.")
    return endpoint.removesuffix("mcp")


def _request(client: httpx.Client, path: str, **kwargs) -> dict:
    try:
        response = client.request("POST" if kwargs else "GET", path, **kwargs)
        if response.status_code == 429:
            raise AuthError("Limite temporário do OAuth. Aguarde antes de tentar novamente.")
        if response.status_code not in {200, 201}:
            if path == "token" and response.status_code in {400, 401, 403}:
                raise AuthError(_RELOGIN)
            raise AuthError(f"Serviço OAuth indisponível (HTTP {response.status_code}).")
        data = response.json()
    except (httpx.HTTPError, ValueError):
        raise AuthError("Falha ao consultar o serviço OAuth do FirmaOS.") from None
    if not isinstance(data, dict):
        raise AuthError("Resposta OAuth inválida.")
    return data


def _supports(metadata, key, required):
    values = metadata.get(key)
    return isinstance(values, list) and all(item in values for item in required)


def _discovery(client, issuer, endpoint, scope):
    resource = _request(client, ".well-known/oauth-protected-resource/mcp")
    metadata = _request(client, ".well-known/oauth-authorization-server")
    if (
        resource.get("resource") != endpoint
        or resource.get("authorization_servers") != [issuer]
        or metadata.get("issuer") != issuer
        or metadata.get("authorization_endpoint") != issuer + "authorize"
        or metadata.get("registration_endpoint") != issuer + "register"
        or metadata.get("token_endpoint") != issuer + "token"
        or metadata.get("authorization_response_iss_parameter_supported") is not True
        or not _supports(metadata, "code_challenge_methods_supported", ["S256"])
    ):
        raise AuthError("Os endereços ou métodos OAuth não correspondem ao FirmaOS.")
    if not all(
        _supports(source, "scopes_supported", scope.split()) for source in (metadata, resource)
    ):
        raise AuthError("O modo de autorização pedido não está disponível neste servidor.")


def _register(client, redirect, scope):
    proposal = {
        "client_name": "FirmaOS SaaS CLI",
        "redirect_uris": [redirect],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "scope": scope,
    }
    created = _request(client, "register", json=proposal)
    identifier = str(created.get("client_id", ""))
    try:
        UUID(identifier)
    except ValueError:
        raise AuthError("O registro OAuth não retornou um identificador válido.") from None
    if (
        created.get("redirect_uris") != proposal["redirect_uris"]
        or created.get("token_endpoint_auth_method") != "none"
        or created.get("client_secret") is not None
        or set(str(created.get("scope", "")).split()) != set(scope.split())
    ):
        raise AuthError("O registro OAuth não confirmou a configuração solicitada.")
    return identifier


def _valid_credentials(data, mode):
    return (
        isinstance(data, dict)
        and re.fullmatch(
            r"fmos_" + _PREFIX[mode] + r"_[A-Za-z0-9_-]{43}", str(data.get("access_token"))
        )
        and re.fullmatch(
            r"fmos_mcp_refresh_[A-Za-z0-9_-]{1,8192}={0,2}", str(data.get("refresh_token"))
        )
    )


class Auth:
    def __init__(self, profile="default", *, endpoint=DEFAULT_ENDPOINT, storage=None):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", profile):
            raise AuthError(
                "Use de 1 a 64 letras, números, pontos, hífens ou sublinhados no perfil."
            )
        self.profile = profile
        self.endpoint = endpoint
        self.issuer = _issuer_for(endpoint)
        self.store = SessionStore(profile, endpoint, storage)
        self._bound_client = None

    def _client(self):
        return httpx.Client(
            base_url=self.issuer, timeout=15, follow_redirects=False, trust_env=False
        )

    def _exchange(self, client, client_id, requested, **params):
        started = int(time.time())
        data = _request(
            client, "token", data={"resource": self.endpoint, "client_id": client_id, **params}
        )
        scopes = set(str(data.get("scope", "")).split())
        mode = next((k for k, v in SCOPES.items() if scopes == set(v.split())), None)
        duration = data.get("expires_in")
        if (
            mode is None
            or not scopes <= set(requested.split())
            or type(duration) is not int
            or not 0 < duration <= 3600
            or str(data.get("token_type", "")).lower() != "bearer"
            or not _valid_credentials(data, mode)
        ):
            raise AuthError(
                "O FirmaOS não confirmou as credenciais esperadas. Faça login novamente."
            )
        record = {
            "storage": self.store.storage,
            "mode": mode,
            "expires": started + duration,
            "credentials": {
                "client_id": client_id,
                "access_token": data["access_token"],
                "refresh_token": data["refresh_token"],
            },
        }
        self.store.save(record)
        return record

    def login(self, mode="perfil", *, timeout=300, open_browser=True, show_url=None):
        if mode not in SCOPES:
            raise AuthError("Modo OAuth desconhecido.")
        scope = SCOPES[mode]
        verifier = secrets.token_urlsafe(64)
        challenge = (
            base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
        )
        state = secrets.token_urlsafe(32)
        with self.store.locked(), self._client() as client:
            self.store.check_available()
            _discovery(client, self.issuer, self.endpoint, scope)
            client_id = None

            def prepare(redirect):
                nonlocal client_id
                client_id = _register(client, redirect, scope)
                return (
                    self.issuer
                    + "authorize?"
                    + urlencode(
                        {
                            "response_type": "code",
                            "client_id": client_id,
                            "redirect_uri": redirect,
                            "state": state,
                            "resource": self.endpoint,
                            "scope": scope,
                            "code_challenge": challenge,
                            "code_challenge_method": "S256",
                        }
                    )
                )

            code, redirect = browser_consent(
                self.issuer, state, prepare, timeout, open_browser, show_url
            )
            record = self._exchange(
                client,
                client_id,
                scope,
                grant_type="authorization_code",
                redirect_uri=redirect,
                code=code,
                code_verifier=verifier,
            )
            self._bound_client = client_id
            return self._describe(record)

    def _describe(self, record):
        mode = record.get("mode") if record else None
        expires = record.get("expires") if record else None
        if record is not None and (
            not isinstance(mode, str)
            or mode not in SCOPES
            or type(expires) is not int
            or not 0 < expires < 253402300800
        ):
            raise AuthError("Sessão local inválida. Faça login novamente.")
        # A keyring marker is public metadata. An offline status must not unlock the vault.
        credentials = record.get("credentials") if record else None
        if record is None:
            state = "absent"
        elif record.get("refreshing"):
            state = "refresh_interrupted"
        elif self.store.storage == "keyring" and credentials is None:
            state = "vault_unchecked"
        elif _valid_credentials(credentials, mode) and credentials.get("client_id"):
            state = "present"
        else:
            state = "incomplete"
        return {
            "authenticated": None if state == "vault_unchecked" else state == "present",
            "local_record": record is not None,
            "credentials_state": state,
            "online_verified": False,
            "profile": self.profile,
            "endpoint": self.endpoint,
            "storage": self.store.storage,
            "mode": mode,
            "scopes": SCOPES.get(mode, "").split(),
            "expires_at": datetime.fromtimestamp(expires, UTC).isoformat() if expires else None,
        }

    def status(self) -> dict:
        """Local session only. Use consultar_escritorio_atual to verify live permissions."""
        if not self.store.path.parent.exists():
            return self._describe(None)
        with self.store.locked():
            return self._describe(self.store.read())

    def token(self, *, rejected: str | None = None) -> str:
        """Refresh once across processes, including simultaneous HTTP 401 responses."""
        with self.store.locked():
            record = self.store.read(secrets=True)
            if not record:
                raise AuthError("Perfil sem conexão. Execute o login do FirmaOS.")
            info = self._describe(record)
            if info["credentials_state"] == "incomplete":
                raise AuthError("Credenciais locais inválidas. Faça login novamente.")
            if not info["authenticated"]:
                raise AuthError(_RELOGIN)
            credentials = record["credentials"]
            # A command may span several requests. A simultaneous login in a
            # second terminal must not move the rest of a batch to another office.
            if self._bound_client not in (None, credentials["client_id"]):
                raise AuthError(
                    "A sessão mudou em outro terminal. Confira o escritório antes de continuar."
                )
            self._bound_client = credentials["client_id"]
            if record["expires"] > time.time() + 45 and rejected != credentials["access_token"]:
                return credentials["access_token"]
            self.store.mark_refresh(record)
            try:
                with self._client() as client:
                    renewed = self._exchange(
                        client,
                        credentials["client_id"],
                        SCOPES[record["mode"]],
                        grant_type="refresh_token",
                        refresh_token=credentials["refresh_token"],
                        scope=SCOPES[record["mode"]],
                    )
            except AuthError as exc:
                raise AuthError(
                    f"Não foi possível renovar a conexão. {exc} Reinicie o login."
                ) from None
            return renewed["credentials"]["access_token"]

    def logout(self):
        """Delete the local login. This provider offers revocation only in the web UI."""
        if self.store.path.parent.exists():
            with self.store.locked():
                self.store.clear()
        return self._describe(None)
