"""Cliente de MCP Streamable HTTP para os três serviços stateless do FirmaOS."""

from __future__ import annotations

import json
import re
from uuid import uuid4

import click
import httpx

from .. import __version__
from .contracts import effective_schema, grouped_operation, local_tool

PROTOCOL = "2025-06-18"
_HISTORY_LINK = re.compile(r"/mcp\\?/historico#", re.IGNORECASE)


def has_history_link(value):
    """Catch links even inside JSON text blocks in a raw MCP envelope."""
    if isinstance(value, dict):
        return any(has_history_link(k) or has_history_link(v) for k, v in value.items())
    if isinstance(value, list):
        return any(map(has_history_link, value))
    return isinstance(value, str) and _HISTORY_LINK.search(value) is not None


def safe_message(value) -> str:
    text = str(value)
    if has_history_link(text):
        return "A mensagem continha um link privado de histórico e foi ocultada."
    text = re.sub(
        r"(?i)\b(?:bearer\s+\S+|fmos_\w+_[\w-]{12,}|eyJ[\w-]+\.[\w-]+\.[\w-]+)",
        "[credencial]",
        text,
    )
    return "".join(c for c in text if c.isprintable() or c == "\n")[:2400]


class Failure(click.ClickException):
    def __init__(self, message, code=1):
        super().__init__(safe_message(message))
        self.exit_code = code


def _valid_block(block):
    if not isinstance(block, dict):
        return False
    kind = block.get("type")
    if kind == "text":
        return isinstance(block.get("text"), str)
    if kind in ("audio", "image"):
        return all(isinstance(block.get(k), str) and block[k] for k in ("data", "mimeType"))
    if kind == "resource_link":
        return all(isinstance(block.get(k), str) and block[k] for k in ("name", "uri"))
    if kind == "resource":
        resource = block.get("resource")
        return (
            isinstance(resource, dict)
            and isinstance(resource.get("uri"), str)
            and any(isinstance(resource.get(k), str) for k in ("blob", "text"))
        )
    return False


def receipt_payload(data):
    """Look past FastMCP result wrappers without modifying the CLI output."""
    while isinstance(data, dict) and len(data) == 1 and "result" in data:
        data = data["result"]
    return data


def unwrap(result, *, written=False):
    """Validate even raw envelopes. FastMCP can omit text in structured replies."""
    invalid = (
        "Resposta MCP inválida. O resultado da alteração é incerto. "
        "Confira o registro antes de repetir e mantenha a mesma chave."
        if written
        else "Conteúdo de resposta MCP inválido."
    )
    if not isinstance(result, dict) or type(result.get("isError", False)) is not bool:
        raise Failure(invalid, 5)
    content = result.get("content", [])
    if not isinstance(content, list) or not all(map(_valid_block, content)):
        raise Failure(invalid, 5)
    if result.get("isError"):
        msg = "\n".join(str(b.get("text", "")) for b in content)
        raise Failure(msg or "O servidor recusou a ferramenta.", 4)
    data = result.get("structuredContent")
    if (data is not None and not isinstance(data, dict)) or (
        "content" not in result and data is None
    ):
        raise Failure(invalid, 5)
    if data is not None:
        if list(data) == ["result"] and isinstance(data["result"], list):
            data = data["result"]
    else:
        parts = []
        for item in content:
            if item["type"] == "text":
                try:
                    parts.append(json.loads(item["text"]))
                except (ValueError, TypeError):
                    parts.append(item["text"])
            else:
                parts.append(item)
        data = parts[0] if len(parts) == 1 else parts
    if written:
        receipt = receipt_payload(data)
        if not receipt or (isinstance(receipt, str) and not receipt.strip()):
            raise Failure(invalid, 5)
    return data


def _response(response: httpx.Response, request_id: str, progress):
    if response.headers.get("content-type", "").partition(";")[0].strip() == "text/event-stream":
        buf = []
        for line in response.iter_lines():
            if line.startswith("data:"):
                buf.append(line[5:].lstrip())
            elif not line and buf:
                message = json.loads("\n".join(buf))
                buf = []
                if not isinstance(message, dict):
                    raise Failure("Evento MCP inválido.", 5)
                if message.get("id") == request_id:
                    return message
                if message.get("method") == "notifications/progress" and progress:
                    params = message.get("params", {})
                    if not isinstance(params, dict):
                        raise Failure("Progresso MCP inválido.", 5)
                    progress(params)
        if buf:
            return json.loads("\n".join(buf))
        raise Failure("O fluxo terminou sem resposta. Confira o resultado antes de repetir.", 5)
    response.read()
    return response.json()


class McpClient:
    def __init__(self, auth, *, transport=None, timeout=180):
        self.auth = auth
        self._client = httpx.Client(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(timeout, connect=12),
            headers={
                "Accept": "application/json, text/event-stream",
                "User-Agent": "firmaos-saas-cli/" + __version__,
            },
        )
        self._ready = False
        self._tools = None

    def close(self):
        self._client.close()

    def _rpc(self, method, params, *, progress=None, notify=False):
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            body["id"] = uuid4().hex
        token = self.auth.token()
        for attempt in range(2):
            try:
                with self._client.stream(
                    "POST",
                    self.auth.endpoint,
                    json=body,
                    headers={"Authorization": "Bearer " + token, "MCP-Protocol-Version": PROTOCOL},
                ) as response:
                    status = response.status_code
                    if status == 401 and not attempt:
                        token = self.auth.token(rejected=token)
                        continue
                    if status in (401, 403):
                        raise Failure(
                            "Acesso recusado. Confira o perfil, o escritório e a autorização com firmaos login.",
                            3,
                        )
                    if status == 429:
                        raise Failure("Limite de chamadas atingido. Aguarde antes de repetir.", 5)
                    if status == 413:
                        raise Failure(
                            "O servidor recusou o tamanho da chamada. Divida o lote ou use ged enviar.",
                            4,
                        )
                    if status != 200 and not (notify and status in (202, 204)):
                        raise Failure(
                            f"O MCP retornou HTTP {status}. Confira o resultado antes de repetir.",
                            5,
                        )
                    if notify:
                        return None
                    data = _response(response, body["id"], progress)
            except (httpx.HTTPError, ValueError, UnicodeError) as exc:
                raise Failure(
                    "Falha de comunicação com o MCP. Confira o resultado antes de repetir. "
                    "Reutilize a mesma chave em caso de reenvio.",
                    5,
                ) from exc
            if (
                not isinstance(data, dict)
                or data.get("jsonrpc") != "2.0"
                or data.get("id") != body["id"]
            ):
                raise Failure("Resposta MCP de outra chamada ou em formato inválido.", 5)
            if "error" in data:
                error = data["error"]
                if (
                    "result" in data
                    or not isinstance(error, dict)
                    or not isinstance(error.get("message"), str)
                ):
                    raise Failure("Resposta de erro MCP inválida.", 5)
                raise Failure(error["message"], 4)
            if not isinstance(data.get("result"), dict):
                raise Failure("O MCP não devolveu um resultado válido.", 5)
            return data["result"]

    def initialize(self):
        if not self._ready:
            result = self._rpc(
                "initialize",
                {
                    "protocolVersion": PROTOCOL,
                    "capabilities": {},
                    "clientInfo": {"name": "firmaos-saas-cli", "version": __version__},
                },
            )
            if result.get("protocolVersion") != PROTOCOL:
                raise Failure("O servidor não confirmou a versão do protocolo MCP.", 5)
            self._rpc("notifications/initialized", {}, notify=True)
            self._ready = True

    def tools(self):
        if self._tools is None:
            self.initialize()
            results, seen, params = {}, set(), {}
            while True:
                page = self._rpc("tools/list", params)
                if not isinstance(page.get("tools"), list):
                    raise Failure("Catálogo MCP inválido.", 5)
                for spec in page["tools"]:
                    name = spec.get("name") if isinstance(spec, dict) else None
                    if (
                        not isinstance(name, str)
                        or not name.strip()
                        or not isinstance(spec.get("inputSchema", {}), dict)
                        or not isinstance(spec.get("inputSchema", {}).get("properties", {}), dict)
                        or not isinstance(spec.get("inputSchema", {}).get("required", []), list)
                        or not isinstance(spec.get("annotations", {}), dict)
                        or any(
                            spec.get(k) is not None and not isinstance(spec[k], str)
                            for k in ("title", "description")
                        )
                    ):
                        raise Failure("Ferramenta inválida no catálogo MCP.", 5)
                    if "inputSchema" in spec:
                        try:
                            # Check the shape without changing the server's tools/list.
                            effective_schema(name, spec["inputSchema"])
                        except (AttributeError, TypeError, ValueError) as exc:
                            raise Failure("Parâmetros de paginação MCP inválidos.", 5) from exc
                    if name in results:
                        raise Failure("O MCP enviou ferramentas duplicadas.", 5)
                    results[name] = spec
                cursor = page.get("nextCursor")
                if cursor is None or cursor == "":
                    break
                if not isinstance(cursor, str) or not cursor.strip():
                    raise Failure("Cursor inválido no catálogo MCP.", 5)
                if cursor in seen or len(seen) >= 1000:
                    raise Failure("Paginação do MCP inconsistente.", 5)
                seen.add(cursor)
                params = {"cursor": cursor}
            self._tools = results
        return self._tools

    def describe(self, name):
        spec = self.tools().get(name)
        if spec is None:
            raise Failure(
                f"Ferramenta indisponível nesta conexão: {name}. Confira firmaos quem-sou e firmaos ferramentas.",
                3,
            )
        return spec

    def call(self, name, arguments, *, progress=None, raw=False):
        grouped = grouped_operation(name, arguments)
        self.initialize()
        params = {"name": name, "arguments": arguments}
        if progress:
            params["_meta"] = {"progressToken": uuid4().hex}
        result = self._rpc("tools/call", params, progress=progress)
        # Do not discover tools after a write. The live descriptor takes
        # precedence, including when an empty result is valid for a query.
        spec = (self._tools or {}).get(name)
        if spec is None:
            try:
                spec = local_tool(name)
            except click.UsageError:
                spec = {}
        written = (
            grouped["mutating"]
            if grouped
            else spec.get("annotations", {}).get("readOnlyHint") is not True
        )
        value = unwrap(result, written=written)
        return result if raw else value
