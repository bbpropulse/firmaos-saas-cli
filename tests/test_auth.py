"""Exercise the public CLI login through an actual loopback callback and a private issuer."""

import base64
import hashlib
import json
import os
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4

import httpx
import pytest

from cli_anything.firmaos import auth_store
from cli_anything.firmaos.auth import SCOPES, Auth, AuthError

file_store = pytest.mark.skipif(os.name != "posix", reason="Uses the optional POSIX file store")


@pytest.fixture
def issuer(tmp_path, monkeypatch):
    monkeypatch.setenv("FIRMAOS_CLI_HOME", str(tmp_path))
    if os.name == "nt":
        # Keep the OAuth flow real on Windows, isolate the CI user's credential vault.
        state = {}
        vault = SimpleNamespace(
            get_password=lambda service, user: state.get((service, user)),
            set_password=lambda service, user, password: state.update({(service, user): password}),
            delete_password=lambda service, user: state.pop((service, user), None),
        )
        monkeypatch.setattr(auth_store, "_keyring", lambda: vault)
        monkeypatch.setenv("FIRMAOS_CLI_STORAGE", "keyring")
    else:
        monkeypatch.setenv("FIRMAOS_CLI_STORAGE", "file")
    provider = SimpleNamespace(
        exchanges=[],
        clients={},
        grant=None,
        reject=False,
        metadata={},
        redirect=False,
        callbacks=[],
        rejected=[],
        attempts=[],
    )

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, data, status=200):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_GET(self):
            scopes = ["mcp:read", "mcp:write", "mcp:manage", "mcp:operate"]
            if self.path == "/.well-known/oauth-protected-resource/mcp":
                self.reply(
                    {
                        "resource": endpoint,
                        "authorization_servers": [origin],
                        "scopes_supported": scopes,
                    }
                )
            elif self.path == "/.well-known/oauth-authorization-server":
                self.reply(
                    {
                        "issuer": origin,
                        "scopes_supported": scopes,
                        "authorization_endpoint": origin + "authorize",
                        "registration_endpoint": origin + "register",
                        "token_endpoint": origin + "token",
                        "code_challenge_methods_supported": ["S256"],
                        "authorization_response_iss_parameter_supported": True,
                        **provider.metadata,
                    }
                )
            else:
                self.reply({}, 404)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["content-length"]))
            if self.path == "/register":
                client_id = str(uuid4())
                client = json.loads(raw)
                provider.clients[client_id] = client
                self.reply(dict(client, client_id=client_id), 201)
                return
            if self.path != "/token":
                self.reply({}, 404)
                return
            params = dict(parse_qsl(raw.decode()))
            provider.exchanges.append(params)
            if provider.reject:
                self.reply({"error": "invalid_grant", "error_description": "never-print-this"}, 400)
                return
            if provider.redirect:
                self.send_response(307)
                self.send_header("Location", origin + "bad")
                self.end_headers()
                return
            mode = provider.grant or next(
                mode
                for mode, s in SCOPES.items()
                if s == provider.clients[params["client_id"]]["scope"]
            )
            prefix = {"consulta": "oat", "perfil": "oot", "edicao": "owt", "gestao": "omt"}[mode]
            seq = len(provider.exchanges)
            self.reply(
                {
                    "token_type": "Bearer",
                    "scope": SCOPES[mode],
                    "expires_in": 1800,
                    "access_token": f"fmos_{prefix}_" + str(seq) * 43,
                    "refresh_token": f"fmos_mcp_refresh_token{seq}=",
                }
            )

    def authorize(url):
        assert url.startswith(origin + "authorize?")
        params = dict(parse_qsl(urlsplit(url).query))
        provider.attempts.append(params)
        redirect = params["redirect_uri"]
        assert redirect.startswith("http://127.0.0.1:")
        assert urlsplit(redirect).port and urlsplit(redirect).path == "/callback"
        fields = {"state": params["state"], "iss": origin, "code": "fmos_mcp_code_local="}
        with httpx.Client(trust_env=False) as browser:
            for item in provider.rejected:
                query, extra, headers = item
                invalid = browser.get(
                    redirect + "?" + urlencode(fields | query) + extra, headers=headers
                )
                assert invalid.status_code == 400
            if provider.grant == "cancel":
                fields.pop("code")
                fields["error"] = "access_denied"
            callback = browser.get(redirect, params=fields)
        assert callback.status_code == 200
        assert "no-store" in callback.headers["cache-control"]
        assert "fmos_" not in callback.text and "state=" not in callback.text
        provider.callbacks.append(callback)
        return True

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        origin = f"http://127.0.0.1:{server.server_port}/"
        endpoint = origin + "mcp"
        provider.endpoint = endpoint
        provider.authorize = authorize
        provider.auth = Auth("escritorio", endpoint=endpoint)
        monkeypatch.setattr(webbrowser, "open", authorize)
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield provider
        finally:
            server.shutdown()
            worker.join()


def test_login_callback_is_bound_to_browser_verifier_and_profile(issuer, capsys):
    auth = issuer.auth
    assert not auth.status()["authenticated"]
    issuer.rejected = [
        ({"iss": "https://outro.invalid/"}, "", {}),
        ({"state": "outro"}, "", {}),
        ({}, "&code=extra", {}),
        ({}, "", {"Host": "outro.invalid"}),
    ]
    result = auth.login()
    assert result["mode"] == "perfil" and result["scopes"] == ["mcp:read", "mcp:operate"]
    if os.name == "nt":
        assert auth.status()["credentials_state"] == "vault_unchecked"
    else:
        assert result == auth.status()
    request = issuer.attempts[0]
    client = issuer.clients[request["client_id"]]
    exchange = issuer.exchanges[0]
    assert client["redirect_uris"] == [request["redirect_uri"]] == [exchange["redirect_uri"]]
    assert client["token_endpoint_auth_method"] == "none" and "client_secret" not in exchange
    assert client["grant_types"] == ["authorization_code", "refresh_token"]
    assert request["scope"] == client["scope"] == "mcp:read mcp:operate"
    assert exchange["resource"] == request["resource"] == issuer.endpoint
    assert exchange["grant_type"] == "authorization_code" and request["response_type"] == "code"
    verifier = exchange["code_verifier"]
    assert "code_verifier" not in request and "code_challenge" not in exchange
    assert request["code_challenge_method"] == "S256"
    assert request["code_challenge"] == base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).decode().rstrip("=")
    assert "fmos_" not in str(result) + str(capsys.readouterr())
    assert auth.token().startswith("fmos_oot_")
    if os.name == "posix":
        assert auth.store.path.stat().st_mode & 0o777 == 0o600
        assert auth.store.path.parent.stat().st_mode & 0o777 == 0o700
    else:
        assert "credentials" not in json.loads(auth.store.path.read_text())
    assert not Auth("outro", endpoint=issuer.endpoint).status()["authenticated"]
    assert not Auth(auth.profile).status()["authenticated"]
    assert not auth.logout()["authenticated"]
    assert not auth.store.path.exists()
    with pytest.raises(AuthError, match="login"):
        auth.token()


@pytest.mark.parametrize("mode", list(SCOPES))
def test_supported_modes_and_explicit_url_prompt(issuer, mode):
    result = issuer.auth.login(mode, open_browser=False, show_url=issuer.authorize)
    assert result["scopes"] == SCOPES[mode].split()
    assert len(issuer.callbacks) == 1


def test_chosen_scope_is_never_upgraded_and_only_one_process_rotates(issuer):
    issuer.grant = "consulta"
    auth = issuer.auth
    assert auth.login()["mode"] == "consulta"
    first = auth.token()
    with ThreadPoolExecutor(4) as pool:
        results = list(
            pool.map(
                lambda _: Auth(auth.profile, endpoint=issuer.endpoint).token(rejected=first),
                range(4),
            )
        )
    assert first != auth.token() and set(results) == {auth.token()}
    assert len(issuer.exchanges) == 2
    refresh = issuer.exchanges[1]
    assert refresh["grant_type"] == "refresh_token" and refresh["scope"] == "mcp:read"
    assert refresh["refresh_token"] == "fmos_mcp_refresh_token1="
    auth.token(rejected=auth.token())
    assert issuer.exchanges[-1]["refresh_token"] == "fmos_mcp_refresh_token2="


def test_expired_token_renews_and_cannot_be_replayed_after_lost_response(issuer):
    auth = issuer.auth
    auth.login()
    old = auth.token()
    data = json.loads(auth.store.path.read_text())
    data["expires"] = 1
    auth.store.path.write_text(json.dumps(data))
    assert auth.token() != old
    issuer.reject = True
    with pytest.raises(AuthError, match="renovar") as exc:
        auth.token(rejected=auth.token())
    assert "never-print-this" not in str(exc.value)
    issuer.reject = False
    with pytest.raises(AuthError, match="login"):
        auth.token()
    assert not auth.status()["authenticated"]
    assert len(issuer.exchanges) == 3


def test_no_secret_in_keyring_marker_or_status(issuer, monkeypatch):
    state = {}
    vault = SimpleNamespace(
        get_password=lambda service, user: state.get((service, user)),
        set_password=lambda service, user, password: state.update({(service, user): password}),
        delete_password=lambda service, user: state.pop((service, user)),
    )
    monkeypatch.setattr(auth_store, "_keyring", lambda: vault)
    auth = Auth(endpoint=issuer.endpoint, storage="keyring")
    auth.login()
    assert len(state) == 1 and auth.token().startswith("fmos_oot_")
    assert "fmos_" not in auth.store.path.read_text() + str(auth.status())
    assert not auth.logout()["authenticated"] and not state


def test_decline_and_timeout_leave_previous_session_untouched(issuer):
    auth = issuer.auth
    auth.login()
    original = auth.token()
    issuer.grant = "cancel"
    with pytest.raises(AuthError, match="cancelada"):
        auth.login()
    with pytest.raises(AuthError, match="tempo"):
        auth.login(open_browser=False, show_url=lambda addr: None, timeout=0.05)
    assert auth.token() == original and len(issuer.exchanges) == 1


def test_nonmatching_metadata_and_redirects_are_rejected(issuer):
    issuer.metadata = {"token_endpoint": issuer.endpoint}
    with pytest.raises(AuthError, match="métodos"):
        issuer.auth.login()
    assert not issuer.clients
    issuer.metadata = {}
    issuer.redirect = True
    with pytest.raises(AuthError, match="307"):
        issuer.auth.login()
    assert not issuer.auth.status()["authenticated"]


def test_rejects_scope_widening_unsafe_files_and_names(issuer):
    issuer.grant = "perfil"
    with pytest.raises(AuthError, match="credenciais"):
        issuer.auth.login("consulta")
    assert not issuer.auth.status()["authenticated"]
    issuer.auth.login()
    if os.name == "posix":
        issuer.auth.store.path.chmod(0o644)
        with pytest.raises(AuthError, match="0600"):
            issuer.auth.token()
    with pytest.raises(AuthError):
        Auth("../../arquivo")
    for address in (
        "http://example.org/mcp",
        "https://user@example.org/mcp",
        "https://example.org/mcp?token=bad",
    ):
        with pytest.raises(AuthError):
            Auth(endpoint=address)


def test_new_login_never_switches_a_batch_between_offices(issuer):
    first = issuer.auth
    first.login()
    original = first.token()
    other = Auth(first.profile, endpoint=issuer.endpoint)
    other.login()
    assert other.token() != original
    with pytest.raises(AuthError, match="mudou"):
        first.token(rejected=original)
    assert len(issuer.exchanges) == 2


def test_vault_unavailable_prevents_consent_without_leaking_details(issuer, monkeypatch):
    def locked():
        raise RuntimeError("never-show-this")

    monkeypatch.setattr(auth_store, "_keyring", locked)
    auth = Auth(endpoint=issuer.endpoint, storage="keyring")
    assert not auth.status()["authenticated"]
    with pytest.raises(AuthError, match="cofre") as exc:
        auth.login()
    assert not issuer.clients and "never-show-this" not in str(exc.value)


@file_store
def test_no_symlink_session_read(issuer, tmp_path):
    auth = issuer.auth
    auth.login()
    path = auth.store.path
    source = tmp_path / "private"
    path.replace(source)
    path.symlink_to(source)
    with pytest.raises(AuthError):
        auth.token()
    assert source.exists()


def test_click_login_status_and_logout_use_same_private_session(issuer, monkeypatch):
    from click.testing import CliRunner

    from cli_anything.firmaos import firmaos_cli

    runner = CliRunner()
    monkeypatch.setattr(
        firmaos_cli, "Auth", lambda profile: Auth(profile, endpoint=issuer.endpoint)
    )

    def run(*args):
        result = runner.invoke(firmaos_cli.cli, ["--perfil", "equipe", "--json", *args])
        assert result.exit_code == 0, type(result.exception)
        assert "fmos_" not in result.output
        return json.loads(result.stdout)

    assert not run("status")["authenticated"]
    info = run("login")
    assert info["mode"] == "perfil" and info["profile"] == "equipe"
    if os.name == "nt":
        assert run("status")["credentials_state"] == "vault_unchecked"
    else:
        assert run("status") == info
    assert not run("logout")["authenticated"]
    assert not run("status")["authenticated"]
    assert len(issuer.clients) == len(issuer.callbacks) == 1


@pytest.mark.parametrize(
    "store,state,authenticated",
    [
        pytest.param("file", "incomplete", False, marks=file_store),
        ("keyring", "vault_unchecked", None),
    ],
)
def test_status_distinguishes_profile_and_credentials_without_opening_keyring(
    monkeypatch, tmp_path, store, state, authenticated
):
    monkeypatch.setenv("FIRMAOS_CLI_HOME", str(tmp_path))
    a = Auth("offline", storage=store)
    monkeypatch.setattr(a.store, "_vault", lambda *_: pytest.fail("status opened vault"))
    assert a.status()["credentials_state"] == "absent"
    with a.store.locked():
        a.store._replace({"storage": store, "expires": 2000000000, "mode": "perfil"})
    info = a.status()
    assert info["credentials_state"] == state and info["authenticated"] is authenticated
    assert info["local_record"] and not info["online_verified"]
    if store == "file":
        with pytest.raises(AuthError, match="Credenciais"):
            a.token()
