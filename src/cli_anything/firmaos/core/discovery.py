"""Use only operations made visible by the current connection's tools/list."""

import shlex
import unicodedata

from .contracts import local_tool
from .mcp import Failure
from .parameters import writing

CENTRAL_PREPARE = "preparar_operacao_da_central"
_CENTRAL_LIST = "listar_operacoes_da_central"


def fold(text):
    return "".join(
        c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c)
    )


def service(tools):
    if "portal_meu_acesso" in tools:
        return "portal"
    if "listar_escritorios_da_central" in tools or "listar_operacoes_da_central" in tools:
        return "central"
    return "escritorio"


def identity(client, raw):
    tools = client.tools()
    source = service(tools)
    name = "portal_meu_acesso" if source == "portal" else "consultar_escritorio_atual"
    if source != "central" and name in tools:
        return client.call(name, {}, raw=True) if raw else client.call(name, {})
    # The Central has no tool for the caller's identity. Never infer a user from a tenant.
    return {
        "servico": source,
        "autenticado": True,
        "identidade_disponivel": False,
        "ferramentas": len(tools),
        "orientacao": "Esta conexão não expõe a identidade. Consulte firmaos ferramentas.",
        **(
            {"escopo": "operacao" if "listar_operacoes_da_central" in tools else "consulta"}
            if source == "central"
            else {}
        ),
    }


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _valid_names(value):
    return isinstance(value, list) and all(_text(name) for name in value)


def checked_descriptor(row):
    """Fields that determine dispatch must come from the authorized descriptor."""
    if (
        not isinstance(row, dict)
        or type(row.get("mutating")) is not bool
        or row.get("method") not in ("POST", "GET", "PUT", "PATCH", "DELETE")
        or ("path" in row and not _text(row["path"]))
        or ("ferramentas" in row and not _valid_names(row["ferramentas"]))
        or any(row.get(k) is not None and not _text(row[k]) for k in ("alias", "operation_id"))
    ):
        raise Failure("Descritor de operação MCP inválido.", 5)
    return row


def operation_rows(value, *, for_api=False):
    """Validate before filtering. A missing effect must never default to a read."""
    rows = [value] if isinstance(value, dict) else value
    if not isinstance(rows, list):
        raise Failure("Catálogo de operações MCP inválido.", 5)
    for row in rows:
        if (
            not isinstance(row, dict)
            or not _text(row.get("alias") or row.get("operation_id"))
            or not _valid_names(row.get("ferramentas"))
            or (not for_api and row.get("efeito") not in ("consulta", "alteracao"))
            or (for_api and not _text(row.get("path")))
        ):
            raise Failure("Operação inválida no catálogo MCP.", 5)
        if for_api:
            checked_descriptor(row)
    return rows


def describe_alias(client, alias):
    if "processa_describe_capability" not in client.tools():
        raise Failure(
            "O catálogo de aliases v1.* não está disponível nesta conexão. "
            "Use firmaos operacoes e firmaos descrever NOME_DA_FERRAMENTA.",
            3,
        )
    return client.call("processa_describe_capability", {"operation_id": alias})


def _central_actions(client):
    # Both tools are restricted to operational connections. Never probe the
    # protected catalog when only read access is available.
    tools = client.tools()
    if _CENTRAL_LIST not in tools or CENTRAL_PREPARE not in tools:
        return {}
    actions = client.call(_CENTRAL_LIST, {})
    if not isinstance(actions, dict) or not all(
        isinstance(spec, dict) and isinstance(spec.get("campos"), dict) for spec in actions.values()
    ):
        raise Failure("Catálogo de ações da Central inválido.", 5)
    return actions


def _central_row(name, spec):
    return {
        "operation_id": name,
        "categoria": "acao",
        "dominio": "central",
        "efeito": "alteracao",
        "descricao": spec.get("titulo", ""),
        "ferramentas": [CENTRAL_PREPARE],
        "dados": spec,
        "comando": (
            f"firmaos executar {CENTRAL_PREPARE} --campo operacao={shlex.quote(name)} "
            "--dados @dados.json --chave CHAVE_UNICA --confirmar"
        ),
        "orientacao": (
            "Este comando só prepara o pedido. A aprovação e a execução são etapas separadas."
        ),
    }


def central_action(client, name):
    if client is None:
        # Only the action names are bundled. A preview never claims live access.
        props = local_tool(CENTRAL_PREPARE)["inputSchema"]["properties"]
        if name in props["operacao"]["enum"]:
            return {
                **_central_row(name, {}),
                "simulacao": True,
                "permissoes_verificadas": False,
                "validacao": "A lista local contém o nome. Consulte os campos com firmaos descrever "
                + name
                + ".",
            }
        return None
    if name in client.tools():
        return None
    spec = _central_actions(client).get(name)
    return _central_row(name, spec) if spec is not None else None


def direct_operations(client, dominio, tipo):
    """Fallback for Portal, Central and read-only office connections."""
    tools = client.tools()
    source = service(tools)
    if dominio and fold(dominio) != source:
        return []
    result = []
    for name, spec in tools.items():
        effect = "alteracao" if writing(spec) else "consulta"
        if tipo and tipo != effect:
            continue
        result.append(
            {
                "operation_id": name,
                "categoria": "ferramenta",
                "dominio": source,
                "efeito": effect,
                "descricao": spec.get("title")
                or (spec.get("description") or "").partition("\n")[0],
                "ferramentas": [name],
                "inputSchema": spec.get("inputSchema", {}),
            }
        )
    if tipo != "consulta":
        result.extend(_central_row(name, spec) for name, spec in _central_actions(client).items())
    return result


def search_direct(client, texto, dominio, modo, limite, inicio):
    rows = direct_operations(client, dominio, modo if modo != "todos" else None)
    term = fold(texto.strip()).replace("_", " ")
    matches = []
    for row in rows:
        searchable = " ".join((row["operation_id"], row["descricao"], *row["ferramentas"]))
        if term in fold(searchable).replace("_", " "):
            matches.append({k: v for k, v in row.items() if k not in ("inputSchema", "dados")})
    end = inicio + limite
    return {
        "operacoes": matches[inicio:end],
        "total": len(matches),
        "next_offset": end if end < len(matches) else None,
    }
