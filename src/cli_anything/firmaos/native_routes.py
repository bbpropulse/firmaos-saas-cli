"""Transport constraints for operations whose OpenAPI schema is insufficient."""

import click

from .core.contracts import local_route
from .native_downloads import ARTIFACT, AUDIT, PIPELINE, RECEIPT, REPORT, SALES, STATEMENT
from .native_invitations import LINKS
from .native_originals import DOCUMENT, EVIDENCE, PORTAL_DOWNLOADS
from .native_receipts import RECEIPTS

_OFFICE = "/api/v1/office"
_PLANS = _OFFICE + "/tasks/imports/plans"
_CRM = {
    _OFFICE + "/crm/journey-documents/download": "firmaos crm baixar-documento",
    _OFFICE + "/crm/journey-packages/download": "firmaos crm baixar-componente",
}
_EXPORTS = {
    _OFFICE + "/timeline/hosted/legacy/fields": "campos-importados tasks|processes",
    _OFFICE + "/work-management/transcripts/{meeting_id}": "transcricao UUID",
    _OFFICE + "/hosted-deliveries": "recibo-saida UUID",
}
_AUTHORIZE = _OFFICE + "/hosted-deliveries/{request_id}/authorize-artifact"
_APPROVE_COMMAND = "firmaos executar autorizar_download_exportacao_escritorio"
_STATEMENTS = _OFFICE + "/finance/hosted-reconciliation/imports"
_STATEMENT_COMMANDS = {
    _STATEMENTS: "firmaos operacao v1.finance.commit_hosted_statement --arquivo ARQUIVO",
    _STATEMENTS
    + "/preview": "firmaos operacao v1.finance.preview_hosted_statement --arquivo ARQUIVO",
}
_PRIVATE = LINKS | RECEIPTS
# Only block generic requests which cannot satisfy the required transport.
_SPECIAL = {
    ("POST", _OFFICE + "/timeline/hosted/migrations/upload-link"): (
        "MCP autorizado",
        "OAuth do perfil do escritório",
        "firmaos historico link ORIGEM --saida ARQUIVO_NOVO",
    ),
    ("POST", _OFFICE + "/hosted-deliveries/download"): (
        "formulário no navegador",
        "titular na web",
        "firmaos web abrir saida-do-escritorio --escritorio SLUG",
    ),
    ("PUT", _OFFICE + "/branding/logo-file"): (
        "logotipo com revisão e SHA-256",
        "sessão do titular",
        "firmaos transferir enviar-logotipo --sessao ARQUIVO --office-id UUID",
    ),
    ("PUT", _OFFICE + "/timeline/hosted/migrations/upload"): (
        "JSONL com ticket de migração",
        "sessão e ticket privado",
        "firmaos historico enviar",
    ),
    **{
        ("POST", _PLANS + "/" + action): (
            "MCP autorizado",
            "OAuth do perfil do escritório",
            "firmaos tarefas " + command,
        )
        for action, command in (
            ("stage", "adicionar-lote"),
            ("approve", "aprovar-plano"),
            ("resume", "retomar-plano"),
        )
    },
}


def route_info(method, path):
    key = (method, path)
    if key in _SPECIAL:
        mode, credential, command = _SPECIAL[key]
        return {"modalidade": mode, "credencial": credential, "comando": command, "generica": False}
    native = "sessão nativa (--sessao)"
    command = f"firmaos api executar {method} {path}"
    credential = native
    mode = "API nativa"
    if method == "POST" and path in _PRIVATE:
        mode = (
            "link privado em arquivo 0600" if path in LINKS else "resposta privada em arquivo 0600"
        )
        command += " --sessao ARQUIVO --saida ARQUIVO_NOVO"
    elif method == "POST" and path in _STATEMENT_COMMANDS:
        mode = "multipart nativo ou importação pelo MCP"
        credential = "OAuth do escritório ou " + native
        command = _STATEMENT_COMMANDS[path]
    elif method == "GET" and path in (AUDIT, RECEIPT):
        mode = "exportação paginada com SHA-256" if path == AUDIT else "PDF com SHA-256"
        command += " --sessao ARQUIVO --escritorio UUID --saida ARQUIVO_NOVO"
    elif method == "GET" and path == STATEMENT:
        mode = "extrato original com SHA-256"
        command += " --sessao ARQUIVO --escritorio UUID --rota import_id=UUID --saida ARQUIVO_NOVO"
    elif method == "GET" and path in PORTAL_DOWNLOADS:
        mode = (
            "arquivo do Portal de até 50 MiB com tamanho conferido e SHA-256 calculado localmente"
        )
        command += " --sessao ARQUIVO"
        if path.startswith(_OFFICE + "/"):
            command += " --escritorio UUID --rota client_id=UUID"
        else:
            command += " --rota slug=SLUG"
        record = "document_id" if "{document_id}" in path else "submission_id"
        command += f" --rota {record}=UUID --saida ARQUIVO_NOVO"
    elif method == "GET" and path in (DOCUMENT, EVIDENCE):
        mode = "link temporário convertido em arquivo privado"
        command += (
            " --sessao ARQUIVO --escritorio UUID --rota document_id=UUID --saida ARQUIVO_NOVO"
        )
        if path == EVIDENCE:
            command += " --filtro client_id=UUID [--filtro process_id=UUID]"
        else:
            command += " (ou firmaos ged baixar UUID --saida ARQUIVO_NOVO via MCP)"
    elif method == "GET" and path == REPORT:
        mode = "planilha XLSX de processos"
        command += " --sessao ARQUIVO --escritorio UUID --rota report_id=UUID --saida NOVO.xlsx"
    elif method == "POST" and path == SALES:
        mode = "CSV de negócios"
        command += " --sessao ARQUIVO --escritorio UUID --rota environment=AMBIENTE --corpo @pedido.json --confirmar --saida NOVO.csv"
    elif method == "POST" and path == PIPELINE:
        mode = "página do funil em CSV com --saida ou consulta JSON"
        credential = "OAuth do escritório ou " + native
        command = "firmaos exportar funil-crm --consulta @consulta.json --saida NOVO.csv"
    elif path == _PLANS:
        mode, command = "consulta de planos", "firmaos tarefas planos"
        credential = "OAuth do escritório ou " + native
    elif method == "POST" and path in _CRM:
        mode = "bloco JSON na API ou arquivo completo no comando específico"
        credential = (
            "MCP do escritório para o arquivo completo. Sessão nativa ou MCP para um bloco."
        )
        command = _CRM[path]
    elif method == "GET" and path in _EXPORTS:
        mode = "consulta JSON ou exportação em arquivo"
        credential = "MCP do escritório para o arquivo. Sessão nativa ou MCP para a consulta."
        command = f"firmaos exportar {_EXPORTS[path]} --saida ARQUIVO_NOVO"
    elif method == "POST" and path == _AUTHORIZE:
        mode, credential, command = (
            "aprovação do download",
            "OAuth do titular via MCP",
            _APPROVE_COMMAND,
        )
    elif method == "POST" and path == ARTIFACT:
        mode = "arquivo ZIP com recibo de uso único"
        credential = "sessão nativa do titular e receipt_id aprovado no MCP"
        command += (
            " --sessao ARQUIVO --escritorio UUID --corpo @receipt_id.json --saida ARQUIVO_NOVO"
        )
    elif local_route(method, path):
        mode = "MCP ou API nativa"
        credential = "OAuth do escritório ou " + native
    return {"modalidade": mode, "credencial": credential, "comando": command, "generica": True}


def check_route(method, path, session, output, files):
    if (method, path) in _SPECIAL:
        mode, _, command = _SPECIAL[(method, path)]
        raise click.UsageError(f"Esta rota exige {mode}. Use {command}.")
    if method == "POST" and path in _CRM and output:
        raise click.UsageError(
            "A rota devolve só um bloco JSON. Para baixar o arquivo completo use "
            + _CRM[path]
            + "."
        )
    if method == "POST" and path == _AUTHORIZE and session:
        raise click.UsageError(
            "A autorização exige o MCP do titular. Use " + _APPROVE_COMMAND + "."
        )
    if method == "POST" and path == ARTIFACT and not (session and output):
        raise click.UsageError("Antes de usar o recibo de download, informe --sessao e --saida.")
    if method == "POST" and path in _STATEMENT_COMMANDS:
        if not session:
            raise click.UsageError(
                "Para o extrato pelo MCP, use " + _STATEMENT_COMMANDS[path] + "."
            )
        if not files:
            raise click.UsageError("A importação nativa exige --arquivo file=CAMINHO e --form.")
    if method == "POST" and path in _PRIVATE and not (session and output):
        raise click.UsageError(
            "A emissão pode gerar um link ou token privado. Informe --sessao e --saida "
            "para gravar a resposta em arquivo novo (0600)."
        )
    if method == "GET" and path == RECEIPT and not (session and output):
        raise click.UsageError("O comprovante PDF exige --sessao e --saida para validação.")
    if method == "GET" and path == STATEMENT and not (session and output):
        raise click.UsageError("Para validar o extrato original, informe --sessao e --saida.")
    if method == "GET" and path in PORTAL_DOWNLOADS and not (session and output):
        raise click.UsageError("Para baixar o arquivo do Portal, informe --sessao e --saida.")
    if session and not output:
        if method == "GET" and path in (DOCUMENT, EVIDENCE):
            raise click.UsageError(
                "O download usa link temporário. Use --saida ARQUIVO_NOVO. "
                + route_info(method, path)["comando"]
            )
        if (method, path) in (("GET", REPORT), ("POST", SALES)):
            raise click.UsageError("A exportação requer --saida ARQUIVO_NOVO.")
