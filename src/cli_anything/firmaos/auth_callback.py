"""Short-lived OAuth loopback receiver. Nothing from the URL enters logs or HTML."""

import queue
import re
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

from .auth_store import AuthError


def _parse_return(path: str, issuer: str, state: str) -> str:
    if len(path) > 24576 or not path.startswith("/callback?") or "#" in path:
        raise ValueError
    items = parse_qsl(
        urlsplit(path).query,
        max_num_fields=5,
        keep_blank_values=True,
        strict_parsing=True,
        errors="strict",
    )
    params = dict(items)
    if (
        len(items) != len(params)
        or params.get("iss") != issuer
        or not secrets.compare_digest(params.get("state", "").encode(), state.encode())
    ):
        raise ValueError
    if "error" in params and "code" not in params:
        return ""
    code = params.get("code", "")
    if (
        set(params) != {"code", "state", "iss"}
        or len(code) > 8192
        or not re.fullmatch(r"fmos_mcp_code_[A-Za-z0-9_-]+={0,2}", code)
    ):
        raise ValueError
    return code


def _handler(issuer: str, state: str, result: queue.Queue):
    class Callback(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_args):
            pass

        def do_GET(self):
            if (
                self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]
                or self.client_address[0] != "127.0.0.1"
            ):
                self._reply(400, "Endereço de retorno inválido.")
                return
            try:
                code = _parse_return(self.path, issuer, state)
            except ValueError:
                self._reply(400, "Retorno inválido. Volte à página de autorização.")
                return
            try:
                self._reply(
                    200,
                    "Autorização recebida. Volte ao terminal para conferir a conexão."
                    if code
                    else "Autorização cancelada. Você pode fechar esta janela.",
                )
            finally:
                try:
                    result.put_nowait(code)
                except queue.Full:
                    pass

        def _reply(self, status: int, message: str):
            nonce = secrets.token_urlsafe(18)
            page = (
                '<!doctype html><html lang="pt-BR"><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                "<title>FirmaOS CLI</title>"
                f'<script nonce="{nonce}">history.replaceState(null,"","/")</script>'
                f'<style nonce="{nonce}">body{{max-width:32em;margin:14vh auto;padding:1.5rem;'
                "font:1.1rem/1.5 system-ui;color:#143235}h1{color:#12645b}</style>"
                f"<main><h1>FirmaOS CLI</h1><p>{message}</p></main></html>"
            ).encode()
            self.send_response(status)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'none'; frame-ancestors 'none'; script-src 'nonce-{nonce}'; "
                f"style-src 'nonce-{nonce}'",
            )
            self.end_headers()
            self.wfile.write(page)

    return Callback


def browser_consent(issuer, state, prepare, timeout, open_browser, show_url):
    if not open_browser and show_url is None:
        raise AuthError("Informe como exibir o endereço de autorização.")
    if not 0 < timeout <= 600:
        raise AuthError("O tempo de espera deve ser positivo e de até 600 segundos.")
    result = queue.Queue(maxsize=1)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(issuer, state, result))
    except OSError:
        raise AuthError("Não foi possível iniciar o retorno OAuth em 127.0.0.1.") from None
    with server:
        redirect = f"http://127.0.0.1:{server.server_port}/callback"
        url = prepare(redirect)
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            if not open_browser or not webbrowser.open(url):
                if show_url is None:
                    raise AuthError("Não foi possível abrir o navegador. Use --sem-navegador.")
                show_url(url)
            try:
                code = result.get(timeout=timeout)
            except queue.Empty:
                raise AuthError(
                    "O tempo para autorizar a conexão terminou. Reinicie o login."
                ) from None
            if not code:
                raise AuthError("Autorização cancelada ou recusada no navegador.")
            return code, redirect
        finally:
            server.shutdown()
            worker.join()
