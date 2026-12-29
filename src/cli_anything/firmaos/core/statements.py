"""Read bank statements for native multipart and the dedicated MCP tools."""

import base64
import json
import os
import stat
from pathlib import Path

import click

from ..terminal.hosted_mcp_access import open_input
from .contracts import validate_inputs, validate_write

STATEMENTS = {
    "v1.finance.preview_hosted_statement": "conferir_extrato_bancario",
    "v1.finance.commit_hosted_statement": "importar_extrato_bancario",
}
_LIMIT = 512 * 1024
MAX_STATEMENT = 10 * 1024 * 1024
_TOO_LARGE = (
    "O pedido MCP com o extrato em base64 ultrapassa 512 KiB. "
    "Use a importação de extratos do aplicativo ou firmaos api executar com --sessao."
)


def read_statement(path, specified, *, mcp):
    """Validate once and send the exact bytes checked, using the transport's own limit."""
    if not path.name or not path.name.isprintable() or chr(92) in path.name:
        raise click.UsageError("Use um nome de arquivo válido.")
    fmt = specified or Path(path.name.strip()[:255]).suffix[1:].lower()
    if fmt not in ("csv", "ofx"):
        raise click.UsageError("Use um extrato CSV ou OFX ou especifique --form format=csv ou ofx.")
    media = "text/csv" if fmt == "csv" else "application/x-ofx"
    try:
        fd = open_input(path)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or not before.st_size:
                raise click.UsageError("Use um arquivo regular de extrato não vazio.")
            if before.st_size > (_LIMIT if mcp else MAX_STATEMENT):
                raise click.UsageError(_TOO_LARGE if mcp else "O extrato deve ter até 10 MiB.")
            data = stream.read(before.st_size + 1)
            after = os.fstat(stream.fileno())
            if len(data) != before.st_size or before.st_mtime_ns != after.st_mtime_ns:
                raise click.UsageError("O extrato mudou durante a leitura. Confira o arquivo.")
            return data, media
    except (OSError, ValueError) as exc:
        raise click.UsageError("Não foi possível ler o extrato. Use um arquivo sem links.") from exc


def statement_arguments(alias, arquivo, fields, chave, aprovacao, preparar, confirmar):
    name = STATEMENTS[alias]
    commit = name == "importar_extrato_bancario"
    if not arquivo or "account_id" not in fields:
        raise click.UsageError(f"Para {name} use --arquivo extrato.csv --form account_id=UUID.")
    mapping = {"account_id": "conta_id", "format": "formato"}
    if commit:
        mapping.update(
            preview_digest="preview_digest",
            request_id="request_id",
            confirm_account_identity="confirmar_identidade_da_conta",
        )
        if "request_id" in fields:
            if chave is not None:
                raise click.UsageError("Informe --chave UUID ou --form request_id=UUID uma vez.")
            chave = fields["request_id"]
        if not isinstance(chave, str) or "preview_digest" not in fields:
            raise click.UsageError(
                "Repita o arquivo com --chave UUID e --form preview_digest=HASH."
            )
        if not (preparar or (confirmar and aprovacao)):
            raise click.UsageError(
                "Use --preparar e depois repita com --confirmar --aprovacao UUID."
            )
    validate_write({"mutating": commit}, chave, aprovacao, preparar, confirmar)
    if fields.keys() - mapping.keys():
        raise click.UsageError("Campos de extrato permitidos: " + ", ".join(mapping))
    data = {mapping[key]: value for key, value in fields.items()}
    if commit:
        data["request_id"] = chave
        if aprovacao:
            data["approval_id"] = aprovacao
    path = Path(arquivo.removeprefix("file="))
    raw, media = read_statement(path, data.get("formato"), mcp=True)
    data["arquivo"] = {
        "field": "file",
        "filename": path.name,
        "media_type": media,
        "content_base64": base64.b64encode(raw).decode("ascii"),
    }
    # Count the whole compact UTF-8 JSON-RPC request including the UUID.hex id.
    request = {
        "jsonrpc": "2.0",
        "id": "0" * 32,
        "method": "tools/call",
        "params": {"name": name, "arguments": data},
    }
    if len(json.dumps(request, separators=(",", ":"), ensure_ascii=False).encode()) > _LIMIT:
        raise click.UsageError(_TOO_LARGE)
    validate_inputs(name, data)
    return name, data
