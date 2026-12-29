"""Integrity and continuation checks for downloads from the hosted UI."""

import csv
import hashlib
import io
import json
import re
import zipfile
import zlib
from datetime import datetime

import click

from . import crm_csv
from .core.mcp import Failure
from .core.statements import MAX_STATEMENT

ARTIFACT = "/api/v1/office/hosted-deliveries/{request_id}/artifact"
AUDIT = "/api/v1/office/operations/audit/export"
RECEIPT = "/api/v1/office/finance/payment-receipts/{nature}/{payment_id}/pdf"
STATEMENT = "/api/v1/office/finance/hosted-reconciliation/imports/{import_id}/source"
REPORT = "/api/v1/office/reports/hosted-processes/{report_id}/download"
SALES = "/api/v1/office/crm/journey/{environment}/sales-export"
PIPELINE = "/api/v1/office/crm/journey-pipeline/export"
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_COLUMNS = "id,actor_name,action,entity_type,created_at"
_MAX_TOTAL = 9_007_199_254_740_991


def _number(value, maximum):
    if not re.fullmatch("[0-9]{1,16}", str(value)) or int(value) > maximum:
        raise ValueError
    return int(value)


def _snapshot(value):
    if not isinstance(value, str):
        raise TypeError
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        raise ValueError
    return instant


def audit_options(params, output):
    if output and output.suffix.lower() == ".csv":
        params.setdefault("format", "csv")
        if params["format"] != "csv":
            raise click.UsageError("Escolha um arquivo .json para o formato JSON.")
    if params.get("format", "json") not in ("json", "csv"):
        raise click.UsageError("Informe --filtro format=csv ou --filtro format=json.")
    if params.get("format") == "csv" and not output:
        raise click.UsageError("O CSV de auditoria exige um novo arquivo em --saida.")
    try:
        offset = _number(params.get("offset", 0), _MAX_TOTAL)
        if not _number(params.get("limit", 10000), 10000):
            raise ValueError
        if offset or "snapshot_at" in params:
            _snapshot(params.get("snapshot_at"))
    except (ValueError, TypeError):
        raise click.UsageError(
            "Use limit entre 1 e 10000 e offset não negativo. "
            "Para continuar, informe --filtro snapshot_at=INSTANTE do recibo anterior."
        ) from None


def _verified_body(response, content_type):
    media = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
    if response.status_code != 200 or media != content_type:
        raise Failure(f"O servidor não confirmou o tipo de arquivo esperado ({content_type}).", 4)
    data = response.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != response.headers.get("X-Content-SHA256", "").lower():
        raise Failure("SHA-256 ausente ou divergente. O arquivo foi descartado.", 4)
    return data, digest


def statement(response, target):
    """The reconciliation service serves the original, with an identity encoding."""
    headers = response.headers
    digest = headers.get("X-Content-SHA256", "").lower()
    length = headers.get("Content-Length")
    if (
        response.status_code != 200
        or headers.get("Content-Type", "").partition(";")[0].strip().lower()
        != "application/octet-stream"
        or headers.get("Content-Encoding", "identity").lower() != "identity"
        or not re.fullmatch("[a-f0-9]{64}", digest)
        or (
            length is not None
            and (not re.fullmatch("[1-9][0-9]{0,7}", length) or int(length) > MAX_STATEMENT)
        )
    ):
        raise Failure("Tipo, tamanho ou SHA-256 do extrato inválido. Arquivo descartado.", 4)
    checksum = hashlib.sha256()
    for block in response.iter_bytes():
        if target.tell() + len(block) > MAX_STATEMENT:
            raise Failure("Extrato maior que 10 MiB. Arquivo descartado.", 4)
        checksum.update(block)
        target.write(block)
    if (
        not target.tell()
        or (length is not None and target.tell() != int(length))
        or checksum.hexdigest() != digest
    ):
        raise Failure("Tamanho ou SHA-256 do extrato divergente. Arquivo descartado.", 4)
    return {"sha256": digest}


def receipt_pdf(response, target):
    data, digest = _verified_body(response, "application/pdf")
    if not data.startswith(b"%PDF-"):
        raise Failure("A assinatura do comprovante não corresponde a um PDF.", 4)
    target.write(data)
    return {"sha256": digest}


def _check_csv(data, exported):
    text = data.decode("utf-8-sig")
    if not text.startswith((_COLUMNS + "\r\n", _COLUMNS + "\n")):
        raise ValueError
    rows = csv.reader(io.StringIO(text, newline=""), strict=True)
    columns = next(rows)
    count = 0
    for row in rows:
        if len(row) != len(columns):
            raise ValueError
        count += 1
    if count != exported:
        raise ValueError


def audit_page(response, params, target):
    csv_format = params.get("format") == "csv"
    data, digest = _verified_body(response, "text/csv" if csv_format else "application/json")
    offset, limit = int(params.get("offset", 0)), int(params.get("limit", 10000))
    headers = response.headers
    try:
        total = _number(headers.get("X-Audit-Total"), _MAX_TOTAL)
        exported = _number(headers.get("X-Audit-Exported"), min(limit, max(0, total - offset)))
        snapshot = headers.get("X-Audit-Snapshot-At")
        instant = _snapshot(snapshot)
        if "snapshot_at" in params and instant != _snapshot(params["snapshot_at"]):
            raise ValueError
        truncated = offset + exported < total
        if headers.get("X-Audit-Truncated") != str(truncated).lower() or (
            truncated and not exported
        ):
            raise ValueError
        if csv_format:
            _check_csv(data, exported)
        else:
            rows = json.loads(data)
            if (
                not isinstance(rows, list)
                or len(rows) != exported
                or not all(isinstance(row, dict) for row in rows)
            ):
                raise ValueError
    except (ValueError, TypeError, csv.Error, RecursionError, OverflowError):
        raise Failure(
            "O conteúdo, a contagem ou o instante da auditoria divergem do lote esperado. "
            "O arquivo foi descartado.",
            4,
        ) from None
    if target is not None:
        target.write(data)
    page = {
        "sha256": digest,
        "total": total,
        "exported": exported,
        "offset": offset,
        "truncated": truncated,
        "snapshot_at": snapshot,
        "next_offset": offset + exported if truncated else None,
        "estado": "parcial" if truncated else "último lote" if offset else "completo",
    }
    if truncated:
        page["continuar"] = (
            "Mantenha os demais filtros e use um novo arquivo em --saida com "
            f"--filtro offset={offset + exported} --filtro snapshot_at={snapshot}."
        )
    if target is None:
        page["registros"] = rows
    return page


def delivery_zip(response, target):
    """Verify the authorized download while streaming the potentially large archive."""
    headers = response.headers
    length = headers.get("Content-Length", "")
    digest = headers.get("X-Content-SHA256", "")
    if (
        response.status_code != 200
        or headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/zip"
        or headers.get("Content-Encoding", "identity").lower() != "identity"
        or not re.fullmatch("[1-9][0-9]{0,10}", length)
        or not re.fullmatch("[0-9a-f]{64}", digest)
    ):
        raise Failure(
            "O servidor não confirmou os dados do ZIP. Confira o recibo antes de repetir.", 4
        )
    size = int(length)
    checksum = hashlib.sha256()
    for block in response.iter_bytes():
        if target.tell() + len(block) > size:
            raise Failure("Pacote maior que o declarado. Confira o recibo antes de repetir.", 4)
        checksum.update(block)
        target.write(block)
    if target.tell() != size or checksum.hexdigest() != digest:
        raise Failure(
            "O ZIP diverge do tamanho ou SHA-256 informado. Confira o recibo antes de repetir.", 4
        )
    return {"sha256": digest}


def _report_file(response, media, maximum):
    if (
        response.status_code != 200
        or response.headers.get("Content-Type", "").partition(";")[0].strip().lower() != media
    ):
        raise Failure("Tipo inesperado na exportação. Arquivo descartado.", 4)
    content = io.BytesIO()
    for block in response.iter_bytes():
        if content.tell() + len(block) > maximum:
            raise Failure("Tamanho da exportação acima do limite local.", 4)
        content.write(block)
    if not content.tell():
        raise Failure("O servidor enviou um arquivo vazio.", 4)
    return content.getvalue()


def report(response, target):
    data = _report_file(response, _XLSX, 64 * 1024 * 1024)
    try:
        if not data.startswith(b"PK\x03\x04"):
            raise ValueError
        with zipfile.ZipFile(io.BytesIO(data)) as book:
            if (
                not {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"}
                <= set(book.namelist())
                or sum(info.file_size for info in book.infolist()) > 512 * 1024 * 1024
                or book.testzip() is not None
            ):
                raise ValueError
    except (ValueError, zipfile.BadZipFile, zlib.error, RuntimeError, EOFError):
        raise Failure("A resposta não é uma planilha XLSX íntegra.", 4) from None
    target.write(data)
    return {"sha256": hashlib.sha256(data).hexdigest()}


def sales(response, target, body):
    data = _report_file(response, "text/csv", 16 * 1024 * 1024)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        raise Failure("O CSV de negócios não está em UTF-8.", 4) from None
    count = len(body["items"])
    crm_csv.verify(text, crm_csv.SALES, count)
    target.write(data)
    return {"sha256": hashlib.sha256(data).hexdigest(), "exportados": count}


def pipeline(response, target, body):
    data = _report_file(response, "application/json", 16 * 1024 * 1024)
    try:
        result = json.loads(data)
    except (ValueError, RecursionError):
        raise Failure("A exportação do funil não retornou o JSON esperado.", 4) from None
    content, receipt = crm_csv.pipeline_page(result, body)
    target.write(content)
    return {"sha256": hashlib.sha256(content).hexdigest(), **receipt}
