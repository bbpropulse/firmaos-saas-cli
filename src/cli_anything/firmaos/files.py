"""Private, resumable transfers for the hosted GED."""

from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import re
import stat
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import click

from .batch_receipts import journal, receipt_option
from .batch_validation import validate_document
from .batches import (
    _INPUT,
    _send_pages,
    client,
    digest,
    dry_run,
    emit,
    emit_batches,
    encoded,
    normalize_items,
    object_result,
    read_input,
    require_confirmation,
    rows,
    uuid_string,
)
from .core.contracts import validate_inputs
from .core.mcp import Failure
from .terminal import hosted_mcp_access as access

_PART = 336 * 1024
_MAX_PENDING = 100
_MAX_PENDING_BYTES = 1000 * 1024 * 1024
_MAX = access._FILE_LIMIT
_OFFICE_MCP = access._DEFAULT_ORIGIN + "/mcp"
_SHA = re.compile(r"[0-9a-f]{64}")
_COMPLETE = "v1.documents.complete_mcp_upload"
_MIME = re.compile(r"[a-zA-Z0-9!#$&^_.+-]+/[a-zA-Z0-9!#$&^_.+-]+")


# Only the built-in table, never the local registry or /etc/mime.types.
# Pin formats with inconsistent defaults across supported Python versions.
_TYPES = mimetypes.MimeTypes(filenames=())
for _suffix, _content_type in {
    ".csv": "text/csv",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".xml": "application/xml",
    ".rtf": "application/rtf",
    ".webp": "image/webp",
}.items():
    _TYPES.add_type(_content_type, _suffix)


def _resume(path):
    if path is None:
        return {}
    try:
        with os.fdopen(access.open_input(path, private=True), "r", encoding="utf-8") as stream:
            prior = read_input(stream)
    except (OSError, ValueError):
        raise click.UsageError("Use o recibo privado original do GED.") from None
    if (
        not isinstance(prior, dict)
        or prior.get("operation_id") != _COMPLETE
        or not isinstance(prior.get("office_id"), str)
        or prior["office_id"] != uuid_string(prior["office_id"])
        or not isinstance(prior.get("input_digest"), str)
        or not _SHA.fullmatch(prior["input_digest"])
        or type(prior.get("total_items")) is not int
        or (
            "upload_plan" in prior
            and (
                not isinstance(prior["upload_plan"], list)
                or len(prior["upload_plan"]) != prior["total_items"]
            )
        )
    ):
        raise click.UsageError("Recibo de envio ao GED inválido.")
    return prior


def _resume_option(command):
    return click.option(
        "--retomar",
        type=click.Path(path_type=Path, exists=True, dir_okay=False),
        metavar="RECIBO",
        help="Confira o escritório e reutilize os tipos MIME e IDs do recibo privado anterior.",
    )(command)


@dataclass(frozen=True)
class _File:
    path: Path
    arguments: dict


def _source(path):
    try:
        if not stat.S_ISREG(path.lstat().st_mode) or not 1 <= path.stat().st_size <= _MAX:
            raise click.UsageError(
                "Use um arquivo regular de 1 byte a 50 MiB, sem links simbólicos."
            )
        with os.fdopen(access.open_input(path), "rb") as stream:
            data = stream.read(_MAX + 1)
        if not 1 <= len(data) <= _MAX:
            raise click.UsageError("Tamanho do arquivo inválido.")
        return data
    except (OSError, ValueError) as exc:
        raise click.UsageError("Não foi possível ler o documento local.") from exc


def _prepare(path, metadata, mime, request_id, expected=None, *, prior=None, index=0):
    if not isinstance(metadata, dict):
        raise click.UsageError("Use um objeto JSON para os metadados em dados.")
    if "filename" in metadata and metadata["filename"] != path.name:
        raise click.UsageError("O nome em dados.filename deve coincidir com o arquivo local.")
    if prior and "upload_plan" in prior:
        plan = prior["upload_plan"]
        saved = plan[index] if index < len(plan) else None
        if (
            not isinstance(saved, dict)
            or not isinstance(saved.get("mime_type"), str)
            or not saved["mime_type"]
            or not isinstance(saved.get("request_id"), str)
            or (mime is not None and mime != saved["mime_type"])
            or (request_id is not None and str(request_id) != saved["request_id"])
        ):
            raise click.UsageError("Tipo MIME ou identificador divergente do recibo original.")
        mime, request_id = saved["mime_type"], saved["request_id"]
    if mime is None:
        mime = _TYPES.guess_type(path.name)[0] or "application/octet-stream"
    if not isinstance(mime, str) or len(mime) > 255 or not _MIME.fullmatch(mime):
        raise click.UsageError("O tipo MIME do documento é inválido.")
    info = {"name": path.stem, "filename": path.name, **metadata}
    validate_document(info)
    if len(encoded(info)) > 48 * 1024:
        raise click.UsageError("Os metadados do arquivo excedem o limite da chamada.")
    data = _source(path)
    checksum = hashlib.sha256(data).hexdigest()
    if expected is not None and checksum != expected:
        raise click.UsageError("O SHA-256 do documento diverge do manifesto local.")
    args = {
        "dados": info,
        "mime_type": mime,
        "file_size": len(data),
        "sha256": checksum,
        "part_size": _PART,
        "confirm": True,
    }
    args["request_id"] = (
        uuid_string(request_id)
        if request_id is not None
        else str(uuid5(NAMESPACE_URL, "firmaos:ged:" + digest(args)))
    )
    return _File(path, args)


def _manifest(stream, prior=None):
    root = (
        Path.cwd()
        if getattr(stream, "name", "-") in ("-", "<stdin>")
        else Path(stream.name).resolve().parent
    )
    entries = []
    seen = set()
    for n, row in enumerate(rows(stream), 1):
        filename = row.get("arquivo")
        if (
            set(row) - {"arquivo", "dados", "mime_type", "request_id", "sha256"}
            or not isinstance(filename, str)
            or not filename
            or "\\" in filename
            or "\x00" in filename
        ):
            raise click.UsageError(
                f"Item {n} inválido. Use arquivo, dados, mime_type, request_id e sha256."
            )
        relative = Path(filename)
        path = root / relative
        if (
            relative.anchor
            or ".." in relative.parts
            or (os.name == "nt" and ":" in filename)
            or not path.is_relative_to(root)
            or path.resolve() != path
        ):
            raise click.UsageError(f"Item {n} fora da pasta do manifesto ou com link simbólico.")
        try:
            entry = _prepare(
                path,
                row.get("dados", {}),
                row.get("mime_type"),
                row.get("request_id"),
                row.get("sha256"),
                prior=prior,
                index=n - 1,
            )
        except click.UsageError as exc:
            raise click.UsageError(f"Item {n} do manifesto. {exc.format_message()}") from exc
        if entry.arguments["request_id"] in seen:
            raise click.UsageError(f"Item {n} com request_id repetido no manifesto.")
        seen.add(entry.arguments["request_id"])
        entries.append(entry)
    return entries


class _ReceiptMismatch(click.ClickException):
    """The transfer might be committed, but its returned proof is inconsistent."""


def _receipt_id(value):
    try:
        identifier = uuid_string(value)
    except click.UsageError as exc:
        raise _ReceiptMismatch("Identificador do recibo de envio inválido.") from exc
    if identifier != value:
        raise _ReceiptMismatch("Identificador do recibo de envio inválido.")
    return identifier


def _receipt(mcp, state, args, expected_id=None, *, checkpoint=None):
    state = object_result(state)
    replayed = state.get("replayed") is True
    if replayed and isinstance(state.get("result_ids"), dict):
        ids = state["result_ids"]
        if any(
            k in ids and k in state and ids[k] != state[k]
            for k in ("upload_id", "document_id", "file_size", "sha256")
        ):
            raise _ReceiptMismatch("O recibo diverge do registro da execução.")
        state = {**ids, **state}
    upload_id = _receipt_id(state.get("upload_id"))
    if expected_id and upload_id != expected_id:
        raise _ReceiptMismatch("O recibo pertence a outra reserva de envio.")
    total = (args["file_size"] + _PART - 1) // _PART
    expected = {
        "file_size": args["file_size"],
        "sha256": args["sha256"],
        "part_size": _PART,
        "total_parts": total,
    }
    for key, value in expected.items():
        if key in state and (type(state[key]) is not type(value) or state[key] != value):
            raise _ReceiptMismatch("O tamanho ou o SHA-256 do recibo diverge do arquivo.")
    if state.get("status") == "completed":
        document_id = _receipt_id(state.get("document_id"))
        if "sha256" in state and "file_size" in state:
            return state
        # The replay ledger may contain only IDs. Reconcile with one read, never
        # another upload or a completion request. A missing hash is not a match.
        if replayed and mcp is not None:
            if checkpoint:
                checkpoint(
                    {
                        "status": "reconciling",
                        "upload_id": upload_id,
                        "document_id": document_id,
                        "request_id": args["request_id"],
                    }
                )
            progress = object_result(
                mcp.call("consultar_envio_documento", {"upload_id": upload_id})
            )
            if progress.get("status") != "completed" or progress.get("document_id") != document_id:
                raise _ReceiptMismatch("O progresso não confirma o documento deste recibo.")
            verified = _receipt(None, progress, args, upload_id)
            return {**state, **verified, "replayed": True}
        raise _ReceiptMismatch("Recibo de conclusão sem tamanho ou SHA-256 verificável.")
    missing = state.get("missing_parts")
    if (
        state.get("status") not in ("receiving", "ready")
        or not expected.keys() <= state.keys()
        or not isinstance(missing, list)
        or any(type(i) is not int or not 1 <= i <= total for i in missing)
        or len(missing) != len(set(missing))
        or (state["status"] == "ready") != (not missing)
    ):
        raise click.ClickException("A reserva não corresponde ao arquivo ou ao progresso esperado.")
    return state


def _upload(mcp, entry, checkpoint):
    args = entry.arguments
    data = _source(entry.path)
    if hashlib.sha256(data).hexdigest() != args["sha256"]:
        raise click.ClickException("O arquivo mudou após a conferência do manifesto.")
    request = dict(args)
    if len(data) <= _PART:
        request["content_base64"] = base64.b64encode(data).decode("ascii")
    # A replay with the same UUID and metadata returns the current state and missing parts.
    state = _receipt(
        mcp, mcp.call("preparar_envio_documento", request), args, checkpoint=checkpoint
    )
    upload_id = state["upload_id"]
    while state["status"] == "receiving":
        checkpoint({**state, "request_id": args["request_id"]})
        number = state["missing_parts"][0]
        chunk = data[(number - 1) * _PART : number * _PART]
        params = {
            "upload_id": upload_id,
            "part_number": number,
            "content_base64": base64.b64encode(chunk).decode("ascii"),
            "sha256": hashlib.sha256(chunk).hexdigest(),
        }
        previous = set(state["missing_parts"])
        state = _receipt(
            mcp, mcp.call("enviar_parte_documento", params), args, upload_id, checkpoint=checkpoint
        )
        if state["status"] != "completed" and not set(state["missing_parts"]) < previous:
            raise click.ClickException("O envio não avançou. Confira a reserva antes de repetir.")
    return {**state, "request_id": args["request_id"]}


def _fits(count, used, size):
    return count < _MAX_PENDING and used + size <= _MAX_PENDING_BYTES


def _plan(entries):
    counts = []
    count = used = 0
    for entry in entries:
        size = entry.arguments["file_size"]
        if not _fits(count, used, size):
            counts.append(count)
            count = used = 0
        count += 1
        used += size
    return [*counts, count]


def _transfer(entries, stage, receipt, prior=None):
    input_digest = digest([e.arguments for e in entries])
    if prior and (prior["total_items"] != len(entries) or prior["input_digest"] != input_digest):
        raise click.UsageError(
            "O manifesto diverge do recibo. Preserve conteúdo, ordem, dados, tipo MIME e IDs. "
            "Para recibos 1.4.0, use o MIME original em --mime ou no campo mime_type."
        )
    if dry_run():
        emit(
            {
                "dry_run": True,
                "stage_only": stage,
                "batch_sizes": _plan(entries),
                "uploads": [
                    {
                        "request_id": entry.arguments["request_id"],
                        "mime_type": entry.arguments["mime_type"],
                        "file_size": entry.arguments["file_size"],
                        "parts": (entry.arguments["file_size"] + _PART - 1) // _PART,
                    }
                    for entry in entries
                ],
            }
        )
        return
    mcp = client()
    report = {
        "stage_only": stage,
        "input_digest": input_digest,
        **({"office_id": prior["office_id"]} if prior else {}),
        # journal persists the whole plan before the first upload, including
        # rows not yet admitted. Exclude paths, metadata and file contents.
        "upload_plan": [
            {"mime_type": entry.arguments["mime_type"], "request_id": entry.arguments["request_id"]}
            for entry in entries
        ],
        "operation_id": _COMPLETE,
        "phase": "uploading",
        "total_items": len(entries),
        "remaining": len(entries),
        "next_item": 1,
        "uploads": [],
        "batches": [],
        "approval_batches": [],
        "counts": {},
    }
    with journal(mcp, report, receipt) as save:

        def checkpoint(state):
            report["active_upload"] = state
            if state["status"] == "reconciling":
                report["needs_review"] = True
            save()

        ready = []
        used = 0
        for index, entry in enumerate(entries, 1):
            size = entry.arguments["file_size"]
            if not _fits(len(ready), used, size):
                break
            try:
                result = _upload(mcp, entry, checkpoint)
            except _ReceiptMismatch as exc:
                report["needs_review"] = True
                exc.message = (
                    f"Arquivo {index}. {exc.format_message()} Confira o GED antes de repetir."
                )
                raise
            except click.ClickException as exc:
                active = report.get("active_upload", {})
                if active.get("status") == "reconciling":
                    exc.message = (
                        f"Arquivo {index}. A consulta não confirmou o recibo de conclusão. "
                        f"Use firmaos ged consultar {active['upload_id']} antes de outro envio."
                    )
                    raise
                # Other reservations may consume part of either quota. Only
                # handle the GED admission refusal, never a generic rate limit.
                message = exc.format_message()
                if ready and "GED aceita até" in message and "arquivos pendentes" in message:
                    break
                exc.message = (
                    f"Falha no arquivo {index}. Repita a entrada inalterada para retomar. {message}"
                )
                raise
            report.pop("active_upload", None)
            report.pop("needs_review", None)
            report["uploads"].append(result)
            report.update(
                remaining=len(entries) - index,
                next_item=index + 1 if index < len(entries) else None,
            )
            if result["status"] == "ready":
                used += size
                ready.append(
                    {
                        "idempotency_key": f"ged.{result['upload_id']}.finish",
                        "path_parameters": {"upload_id": result["upload_id"]},
                        "body": {},
                    }
                )
            save()

        if ready and not stage:
            report["phase"] = "submitting"
            save()
            fixed = {"operation_id": _COMPLETE, "confirm": False, "prepare": True}
            _send_pages(mcp, fixed, [normalize_items(mcp, _COMPLETE, ready)], report, save)
            report["phase"] = "awaiting_approval" if report["approval_batches"] else "submitted"
        else:
            report["phase"] = "staged" if ready else "completed"
    emit_batches(report)


def _download(mcp, identifier, destination, expected):
    if destination.exists() or destination.is_symlink():
        raise click.UsageError("O destino já existe. Escolha um novo arquivo.")
    params = {"documento_id": identifier, "incluir_arquivo": False}
    if expected:
        if not _SHA.fullmatch(expected):
            raise click.UsageError("Informe o SHA-256 com 64 dígitos hexadecimais minúsculos.")
        params["sha256_esperado"] = expected
    plan = object_result(mcp.call("baixar_original_do_documento", params))
    if dry_run():
        return plan
    # Construct the only authorized target locally, never follow an arbitrary URL from tool output.
    url = f"{_OFFICE_MCP}/files/office-originals/{identifier}"
    if expected:
        url += f"?expected_sha256={expected}"
    if (
        mcp.auth.endpoint != _OFFICE_MCP
        or plan.get("document_id") != identifier
        or plan.get("download_url") != url
        or (expected and plan.get("sha256") != expected)
    ):
        raise click.ClickException("O endereço ou a versão do original diverge do pedido.")
    # Share the terminal's bounded download, no-redirect client, SHA verification
    # and private atomic file creation with the other document flows.
    try:
        receipt = access._download_portal_file(
            access._DEFAULT_ORIGIN,
            url.removeprefix(access._DEFAULT_ORIGIN),
            mcp.auth.token(),
            destination,
            plan.get("sha256"),
            expected_size=plan.get("tamanho_bytes"),
            verify_response_hash=True,
        )
    except (OSError, ValueError, HTTPException) as exc:
        raise click.ClickException(
            "O download falhou. Confira o destino, a versão e a integridade do original."
        ) from exc
    return {"document_id": identifier, **receipt}


@click.group()
def ged():
    """Consulte, baixe e envie documentos ao acervo privado."""


@ged.command("listar")
@click.option("--busca", "q")
@click.option("--tipo")
@click.option("--status")
@click.option("--cliente", "cliente_id", type=click.UUID)
@click.option("--processo", "processo_id", type=click.UUID)
@click.option("--limite", "limit", type=click.IntRange(1, 50), default=20)
@click.option("--inicio", "offset", type=click.IntRange(0, 100_000), default=0)
def list_files(**params):
    """Liste os documentos mais recentes visíveis nesta conexão."""
    args = {k: str(v) if k.endswith("_id") else v for k, v in params.items() if v is not None}
    validate_inputs("listar_documentos", args)
    emit(client().call("listar_documentos", args))


@ged.command("detalhes")
@click.argument("documento", type=click.UUID)
def details(documento):
    """Consulte os metadados e vínculos da versão."""
    emit(client().call("consultar_documento", {"documento_id": str(documento)}))


@ged.command("baixar")
@click.argument("documento", type=click.UUID)
@click.option("--saida", type=click.Path(path_type=Path, dir_okay=False), required=True)
@click.option("--sha256", help="Fixe a versão pelo SHA-256 esperado.")
def download(documento, saida, sha256):
    """Baixe o original e valide o SHA-256. Nunca sobrescreve o destino."""
    emit(_download(client(), str(documento), saida, sha256))


@ged.command("enviar")
@click.argument("arquivo", type=click.Path(path_type=Path, exists=True, dir_okay=False))
@click.option("--nome")
@click.option("--processo", type=click.UUID)
@click.option("--cliente", type=click.UUID)
@click.option(
    "--dados", type=_INPUT, help="Metadados JSON adicionais do GED, como previous_version_id."
)
@click.option(
    "--request-id",
    type=click.UUID,
    help="UUID estável do envio. Por padrão deriva do arquivo e dos metadados.",
)
@click.option("--mime", help="Tipo MIME do original.")
@click.option(
    "--somente-enviar", is_flag=True, help="Deixe o arquivo temporário sem solicitar conclusão."
)
@click.option("--confirmar", is_flag=True)
@receipt_option
@_resume_option
def upload(
    arquivo,
    nome,
    processo,
    cliente,
    dados,
    request_id,
    mime,
    somente_enviar,
    confirmar,
    recibo,
    retomar,
):
    """Transfira até 50 MiB e prepare a aprovação pelo chat.

    Repita o mesmo comando com o mesmo conteúdo para retomar as partes faltantes.
    Use outro UUID somente para uma nova solicitação, por exemplo após expiração.
    """
    require_confirmation(confirmar)
    metadata = object_result(read_input(dados)) if dados else {}
    for key, value in (("name", nome), ("process_id", processo), ("client_id", cliente)):
        if value is not None:
            if key in metadata and metadata[key] != str(value):
                raise click.UsageError(f"Valores divergentes para {key}.")
            metadata[key] = str(value)
    prior = _resume(retomar)
    _transfer(
        [_prepare(arquivo, metadata, mime, request_id, prior=prior)], somente_enviar, recibo, prior
    )


@ged.command("lote")
@click.argument("manifesto", type=_INPUT)
@click.option("--somente-enviar", is_flag=True)
@click.option("--confirmar", is_flag=True)
@receipt_option
@_resume_option
def upload_batch(manifesto, somente_enviar, confirmar, recibo, retomar):
    """Transfira um manifesto JSON ou JSONL e prepare grupos de até 100 arquivos.

    Em cada linha use arquivo relativo à pasta do manifesto e, se necessário,
    dados, mime_type, sha256 e request_id. Use - para stdin e a pasta atual.
    O CLI pausa a cada grupo de até 100 arquivos ou 1.000 MiB pendentes.
    Confira com lote revisar. Após aprovação e execução, repita o comando
    com os mesmos arquivos para continuar.
    """
    require_confirmation(confirmar)
    prior = _resume(retomar)
    _transfer(_manifest(manifesto, prior), somente_enviar, recibo, prior)


@ged.command("consultar")
@click.argument("upload_id", type=click.UUID)
def progress(upload_id):
    """Confira a validade, as partes faltantes ou o recibo de um envio."""
    emit(client().call("consultar_envio_documento", {"upload_id": str(upload_id)}))


def _finish_receipt(data, expected, approval):
    # An approval preview binds the upload in its target and its GED snapshot.
    # Completed replays may carry only the persistent IDs in the ledger.
    invalid = f"Conclusão não confirmada. Use firmaos ged consultar {expected} antes de repetir."
    if not isinstance(data, dict):
        raise Failure(invalid, 5)
    status = data.get("status")
    if status in ("conflict", "rejected", "expired", "failed", "error"):
        raise Failure(invalid, 1)
    if (
        data.get("operation_id", _COMPLETE) != _COMPLETE
        or data.get("upload_id", expected) != expected
        or data.get("http_status", 200) not in (200, 201)
    ):
        raise Failure(invalid, 5)
    try:
        if status in ("pending", "approved") and approval is None:
            preview = data["payload_preview"]
            identifier = _receipt_id(data["approval_id"])
            if (
                data.get("id", identifier) != identifier
                or preview["path_parameters"]["upload_id"] != expected
                or preview["ged_upload"]["upload_id"] != expected
            ):
                raise ValueError
        elif status == "completed":
            if approval is not None and data.get("approval_id", approval) != approval:
                raise ValueError
            replayed = data.get("replayed", False)
            ids = data["result_ids"] if replayed is True else data
            if (
                type(replayed) is not bool
                or ids["upload_id"] != expected
                or _receipt_id(ids["document_id"]) != data.get("document_id", ids["document_id"])
                or (
                    "file_size" in data
                    and (type(data["file_size"]) is not int or not 0 < data["file_size"] <= _MAX)
                )
                or ("sha256" in data and not _SHA.fullmatch(data["sha256"]))
            ):
                raise ValueError
        else:
            raise ValueError
    except (ValueError, TypeError, KeyError, _ReceiptMismatch):
        raise Failure(invalid, 5) from None


@ged.command("concluir")
@click.argument("upload_id", type=click.UUID)
@click.option("--aprovacao", type=click.UUID, help="ID da aprovação individual já concedida.")
@click.option("--confirmar", is_flag=True)
def finish(upload_id, aprovacao, confirmar):
    """Prepare a conclusão individual ou execute-a após a aprovação."""
    require_confirmation(confirmar)
    args = {"upload_id": str(upload_id), "confirm": True}
    if aprovacao:
        args["approval_id"] = str(aprovacao)
    result = client().call("concluir_envio_documento", args)
    if not dry_run():
        _finish_receipt(result, args["upload_id"], args.get("approval_id"))
    emit(result)


def register(group: click.Group):
    group.add_command(ged)
