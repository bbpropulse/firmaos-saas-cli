"""Lotes, revisão paginada e aprovação explícita nos contratos do MCP hospedado."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from uuid import UUID, uuid4

import click
from filelock import FileLock, Timeout

from .batch_receipts import _save, journal, receipt_directory, receipt_option
from .core.batch_checks import (
    check_batch_result,
    check_saved_groups,
    normalize_reason,
    raise_for_batch_errors,
)
from .core.batch_conflicts import check_batch_conflict
from .core.business_rules import validate_business
from .core.contracts import local_alias, valid_key
from .core.discovery import describe_alias
from .core.mcp import Failure
from .core.parameters import reject_number, unique

BATCH_BYTES = 512 * 1024
_BATCH = "processa_submit_batch"
_DIGEST = re.compile(r"[a-f0-9]{64}")
_CLIENT_BATCH = ("v1.clients.create", "v1.clients.update")
_INPUT = click.File("r", encoding="utf-8-sig")


def context():
    return click.get_current_context().find_root().obj


def emit(value):
    context()["emit"](value)


def dry_run():
    return context().get("dry_run", False)


class _Simulation:
    def call(self, name, arguments):
        return {
            "dry_run": True,
            "tool": name,
            "fields": sorted(arguments),
            "argument_bytes": len(encoded(arguments)),
        }


def client():
    return _Simulation() if dry_run() else context()["client"]()


def object_result(value):
    if not isinstance(value, dict):
        raise click.ClickException(
            "O MCP não devolveu o objeto esperado. Confira o estado antes de repetir."
        )
    return value


def _parse(raw):
    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject_number)


def read_input(stream, *, records=False):
    """Read the complete input before the first write, including pipes."""
    try:
        raw = stream.read().lstrip("\ufeff")
        try:
            return _parse(raw)
        except (ValueError, RecursionError, click.UsageError):
            if not records:
                raise
            # JSONL delimiters are LF/CRLF. Unicode paragraph separators are valid
            # literal characters inside strings and must survive unchanged.
            items = []
            for number, line in enumerate(raw.split("\n"), 1):
                if not line.strip(" \t\r"):
                    continue
                try:
                    items.append(_parse(line))
                except (ValueError, RecursionError, click.UsageError):
                    raise click.UsageError(f"JSONL inválido na linha {number}.") from None
            return items
    except (OSError, ValueError, RecursionError) as exc:
        raise click.UsageError(
            "Entrada inválida. Confira o JSON em UTF-8 e os campos repetidos."
        ) from exc


def rows(stream):
    data = read_input(stream, records=True)
    if isinstance(data, dict):
        data = data["items"] if set(data) == {"items"} else [data]
    if not isinstance(data, list) or not data or not all(isinstance(row, dict) for row in data):
        raise click.UsageError("Informe uma lista JSON de objetos ou um objeto por linha em JSONL.")
    return data


def encoded(data):
    try:
        return json.dumps(
            data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise click.UsageError("O conteúdo não pode ser representado em JSON UTF-8.") from exc


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def uuid_string(value):
    try:
        return str(UUID(str(value)))
    except ValueError as exc:
        raise click.UsageError("Identificador inválido. Informe um UUID.") from exc


def require_confirmation(confirm):
    if not confirm and not dry_run():
        raise click.UsageError("Use --confirmar para autorizar esta operação.")


def chunks(items, fixed, field, limit, max_bytes):
    """Leave room for JSON-RPC metadata. Reject oversized rows before any submission."""
    base = 1024 + len(encoded({**fixed, field: []}))
    sizes = [len(encoded(row)) + 1 for row in items]
    if any(base + size > max_bytes for size in sizes):
        raise click.UsageError("Um item excede o limite da chamada. Reduza o tamanho do conteúdo.")
    page = []
    size = base
    for item, length in zip(items, sizes, strict=True):
        if len(page) == limit or size + length > max_bytes:
            yield page
            page, size = [], base
        page.append(item)
        size += length
    if page:
        yield page


def _route_parameters(mcp, operation):
    contract = local_alias(operation)
    if contract is None and not dry_run():
        # A newer alias may be available to this connection before the next CLI release.
        remote = object_result(describe_alias(mcp, operation))
        batch = remote.get("envio_em_lote")
        if (
            (remote.get("alias") or remote.get("operation_id")) == operation
            and isinstance(batch, dict)
            and batch.get("ferramenta") == _BATCH
            and isinstance(remote.get("path"), str)
            and remote["path"].startswith("/")
        ):
            contract = {"path": remote["path"], "batch": True}
    if not contract or not contract["batch"]:
        raise click.UsageError(
            "Operação indisponível em lote. Confira firmaos operacoes --em-lote."
        )
    return set(re.findall(r"{(\w+)}", contract["path"]))


def _automatic_key(operation, item, reason=None):
    body = item["body"]
    # The server expands a common reason only in the absence of an individual
    # reason or token. Hash the effective body without expanding the wire payload.
    if (
        reason is not None
        and body.get("identity_review_reason") is None
        and body.get("identity_review_token") is None
    ):
        item = {**item, "body": {**body, "identity_review_reason": reason}}
    return "cli." + digest([operation, item])


def normalize_items(mcp, operation, records, *, reason=None):
    parameters = _route_parameters(mcp, operation)
    items = []
    keys, seen = set(), set()
    for position, record in enumerate(records, 1):
        path = record.get("path_parameters", {})
        if (
            set(record) - {"body", "path_parameters", "idempotency_key"}
            or not isinstance(record.get("body"), dict)
            or not isinstance(path, dict)
        ):
            raise click.UsageError(
                f"Item {position} inválido. Use body, path_parameters e idempotency_key."
            )
        if set(path) != parameters:
            raise click.UsageError(f"Confira path_parameters do item {position} para {operation}.")
        normalized = {k: uuid_string(v) for k, v in path.items()}
        check_batch_conflict(operation, normalized, record["body"], seen, position)
        try:
            validate_business(operation, record["body"])
        except click.UsageError as exc:
            raise click.UsageError(f"Item {position}. {exc.format_message()}") from None
        item = {"body": record["body"], "path_parameters": normalized}
        key = (
            record["idempotency_key"]
            if "idempotency_key" in record
            else _automatic_key(operation, item, reason)
        )
        if not valid_key(key) or key in keys:
            raise click.UsageError(
                f"Item {position} com chave inválida ou repetida. Defina uma idempotency_key única por item."
            )
        if operation in _CLIENT_BATCH and "idempotency_key" not in record:
            identity = ("client", _client_source(operation, item))
            if identity in seen:
                raise click.UsageError(
                    f"Item {position} com ficha repetida. Confira as justificativas e as chaves."
                )
            seen.add(identity)
        keys.add(key)
        items.append({**item, "idempotency_key": key})
    return items


def _client_receipts(directory, operation, office):
    # Never scan user-supplied output directories. Limit discovery to the
    # private CLI folder and bind any prior result to this operation and office.
    for path in directory.glob("*.json"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("rb") as stream:
                if operation.encode() not in stream.read(512):
                    continue
                stream.seek(0)
                previous = json.load(stream)
        except (ValueError, RecursionError):
            continue
        if (
            isinstance(previous, dict)
            and previous.get("operation_id") == operation
            and previous.get("office_id") == office
        ):
            yield previous


def _reserved_client_keys(previous):
    """A lost response is still a reservation. Also read the v1.2 success receipts."""
    invalid = "Recibo de clientes inconsistente. Confira as chaves antes de repetir o envio."
    if "client_keys" in previous:
        keys = previous["client_keys"]
        if not isinstance(keys, dict) or not all(
            valid_key(source) and valid_key(key) for source, key in keys.items()
        ):
            raise click.UsageError(invalid)
        return keys
    keys = {}
    try:
        for page in previous.get("batches", []):
            for row in page["items"]:
                if row["status"] in ("completed", "consumed"):
                    key = row["idempotency_key"]
                    if not valid_key(key):
                        raise click.UsageError(invalid)
                    keys[key] = key
    except (KeyError, TypeError) as exc:
        raise click.UsageError(invalid) from exc
    return keys


def _client_source(operation, item):
    # A reason identifies the request, not the person. Use the same source when
    # a common justification becomes an individual one, or vice versa.
    body = item["body"].copy()
    body.pop("identity_review_reason", None)
    if body.get("identity_review_token") is None:
        body.pop("identity_review_token", None)
    return _automatic_key(operation, {"body": body, "path_parameters": item["path_parameters"]})


def _bind_client_keys(report, fixed, size, records, items, save):
    """Keep identical 1.2 replays stable and stop changed automatic keys after a write."""
    operation = fixed["operation_id"]
    if operation not in _CLIENT_BATCH or all("idempotency_key" in row for row in records):
        return save, None
    # Derive the exact old keys for v1.2 replay, before expanding a common reason.
    original = []
    for record, item in zip(records, items, strict=True):
        if "idempotency_key" in record:
            original.append(item)
        else:
            base = {"body": item["body"], "path_parameters": item["path_parameters"]}
            original.append({**base, "idempotency_key": _automatic_key(operation, base)})
    legacy_digest = digest([fixed, size, original])
    directory = receipt_directory()
    reserved = {}
    for previous in _client_receipts(directory, operation, report["office_id"]):
        if previous.get("input_digest") == legacy_digest:
            # Keys have fixed width. Existing chunk boundaries remain valid.
            for item, old in zip(items, original, strict=True):
                item["idempotency_key"] = old["idempotency_key"]
            report["input_digest"] = legacy_digest
        for source, key in _reserved_client_keys(previous).items():
            reserved.setdefault(source, set()).add(key)

    sources = {}
    for i, (row, item, old) in enumerate(zip(records, items, original, strict=True), 1):
        if "idempotency_key" in row:
            continue
        source, key = _client_source(operation, item), item["idempotency_key"]
        # Older receipts included an inline reason or null token in the source.
        prior = reserved.get(source, set()) | reserved.get(old["idempotency_key"], set())
        if prior and prior != {key}:
            raise click.UsageError(
                f"Item {i} repetido ou com tentativa anterior. Confira o recibo e informe a "
                "idempotency_key explícita. Para retomar, preserve a justificativa e a chave."
            )
        sources[key] = source
    # When --recibo points outside the CLI, retain only hashes and scope here.
    destination = Path(report["receipt_file"])
    indexed = destination.parent == directory and destination.suffix == ".json"
    index = None if indexed else directory / f"{uuid4()}.json"
    report["client_keys"] = {}

    def persist():
        save()
        if index:
            _save(
                index,
                {
                    k: report[k]
                    for k in (
                        "operation_id",
                        "office_id",
                        "input_digest",
                        "client_keys",
                        "unconfirmed_client_keys",
                    )
                    if k in report
                },
            )

    def before_page(page):
        # Persist both the user's receipt and the private lookup before sending.
        # A rejected input must never have the same effect as a missing reply.
        keys = [row["idempotency_key"] for row in page if row["idempotency_key"] in sources]
        if keys:
            report["client_keys"].update({sources[key]: key for key in keys})
            report.setdefault("unconfirmed_client_keys", []).extend(keys)
            report["needs_review"] = True
            persist()

    def save_page():
        uncertain = set(report.get("unconfirmed_client_keys", []))
        for row in report["batches"][-1]["items"]:
            key = row["idempotency_key"]
            if key not in sources:
                continue
            if row["status"] in {"completed", "consumed"}:
                report["client_keys"][sources[key]] = key
            elif row["status"] in {
                "invalid",
                "pending",
                "approved",
                "conflict",
                "rejected",
                "expired",
                "failed",
            }:
                report["client_keys"].pop(sources[key], None)
            else:
                continue
            uncertain.discard(key)
        if uncertain:
            report["unconfirmed_client_keys"] = sorted(uncertain)
        else:
            report.pop("unconfirmed_client_keys", None)
            report.pop("needs_review", None)
        persist()

    return save_page, before_page if fixed["confirm"] else None


def submit_batches(mcp, operation, records, *, prepare=False, reason=None, size=100, receipt=None):
    fixed = {"operation_id": operation, "confirm": not prepare, "prepare": prepare}
    if reason is not None:
        fixed["identity_review_reason"] = normalize_reason(operation, reason)
    items = normalize_items(mcp, operation, records, reason=fixed.get("identity_review_reason"))
    pages = list(chunks(items, fixed, "items", size, BATCH_BYTES))
    if dry_run():
        return {
            "dry_run": True,
            "operation_id": operation,
            "prepare": prepare,
            "confirm": not prepare,
            "permissoes_verificadas": False,
            "validacao": "Operação, rota, estrutura e tamanho. O servidor valida o corpo de cada item.",
            "counts": {"planned": len(items)},
            "batch_sizes": [len(page) for page in pages],
        }
    report = {
        "input_digest": digest([fixed, size, items]),
        "operation_id": operation,
        "total_items": len(items),
        "next_item": 1,
        "next_batch": 1,
        "counts": {},
        "approval_batches": [],
        "batches": [],
    }
    with journal(mcp, report, receipt) as save:
        # Serialize automatic client-key allocation from the first index read to
        # the last committed page, including receipts outside the CLI directory.
        guard = nullcontext()
        if operation in _CLIENT_BATCH and not prepare:
            path = receipt_directory() / f".{operation}.{report['office_id']}.lock"
            guard = FileLock(path, mode=0o600, timeout=0)
        try:
            with guard:
                save_page, before_page = _bind_client_keys(
                    report, fixed, size, records, items, save
                )
                _send_pages(mcp, fixed, pages, report, save_page, before_page=before_page)
        except Timeout:
            raise click.UsageError(
                "Já existe um lote de clientes em andamento neste escritório. "
                "Aguarde e confira o recibo antes de repetir."
            ) from None
    return report


def _send_pages(mcp, fixed, pages, report, save, *, before_page=None):
    operation = fixed["operation_id"]
    counts = Counter()
    pending_ids = set()
    for number, page in enumerate(pages, 1):
        if before_page:
            before_page(page)
        try:
            result = mcp.call(_BATCH, {**fixed, "items": page})
            counts.update(check_batch_result(result, operation, page, seen=pending_ids))
        except click.ClickException as exc:
            if exc.exit_code == 5:
                report["needs_review"] = True
                report["unconfirmed_keys"] = [row["idempotency_key"] for row in page]
            exc.message = f"Falha no lote {number}. Confira o progresso e repita a mesma entrada e chaves. {exc.format_message()}"
            raise
        groups = result.get("approval_batches", [])
        report["batches"].append(result)
        report["counts"] = dict(counts)
        report["approval_batches"].extend(groups)
        if "next_batch" in report:
            report["next_batch"] = number + 1 if number < len(pages) else None
            report["next_item"] = sum(counts.values()) + 1 if number < len(pages) else None
        save()


def emit_batches(result):
    emit(result)
    raise_for_batch_errors(result["counts"])


def _ids(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 100:
        raise click.UsageError("Informe de 1 a 100 identificadores de aprovação.")
    identifiers = [uuid_string(item) for item in value]
    if len(set(identifiers)) != len(identifiers):
        raise click.UsageError("O lote contém aprovações repetidas.")
    return identifiers


def _select(data, group):
    operation = None
    if isinstance(data, dict) and ("items" in data or "batches" in data):
        operation = check_saved_groups(data)
    if isinstance(data, dict) and "approval_batches" in data:
        groups = data["approval_batches"]
        if not isinstance(groups, list) or not groups:
            raise click.UsageError("Este recibo não contém grupos para aprovação.")
        if group is None and len(groups) > 1:
            raise click.UsageError(f"Selecione um grupo com --grupo de 1 a {len(groups)}.")
        if (group or 1) > len(groups):
            raise click.UsageError("Grupo de revisão inexistente.")
        data = groups[(group or 1) - 1]
    elif group is not None:
        raise click.UsageError("--grupo exige o recibo com approval_batches.")
    return _ids(data.get("approval_ids") if isinstance(data, dict) else data), operation


def _checked_digest(value):
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise click.ClickException("Resumo de revisão inválido.")
    return value


def _validate_pages(ids, pages, expected, operation=None):
    if not isinstance(pages, list) or not pages or len(pages) > len(ids):
        raise click.ClickException("Apresente a revisão completa de todas as páginas.")
    found = []
    for index, page in enumerate(pages):
        page = object_result(page)
        if index == 0 and operation is None:
            operation = page.get("operation_id")
        if page.get("operation_id") != operation:
            raise Failure(
                "A operação da revisão diverge do lote. Consulte as aprovações novamente.", 5
            )
        if (
            page.get("manifest_digest") != expected
            or page.get("total") != len(ids)
            or page.get("offset") != len(found)
            or not isinstance(page.get("items"), list)
            or not page["items"]
        ):
            raise click.ClickException("A revisão está incompleta ou o manifesto mudou.")
        for item in page["items"]:
            item = object_result(item)
            if item.get("operation_id", operation) != operation:
                raise Failure(
                    "O item pertence a outra operação. Consulte as aprovações novamente.", 5
                )
            found.append(item.get("id"))
        cursor = len(found) if index + 1 < len(pages) else None
        if page.get("next_offset") != cursor:
            raise click.ClickException("Paginação inconsistente. Confira a revisão novamente.")
    # Some operations are reviewed in UUID order. Decisions always use the original order.
    if (
        len(found) != len(ids)
        or any(not isinstance(v, str) for v in found)
        or set(found) != set(ids)
    ):
        raise click.ClickException("Os itens conferidos não correspondem ao lote.")


def review_batch(mcp, ids, operation=None):
    if dry_run():
        return {"dry_run": True, "tool": "processa_review_approval_batch", "count": len(ids)}
    pages = []
    offset = 0
    while True:
        page = object_result(
            mcp.call(
                "processa_review_approval_batch",
                {"approval_ids": ids, "offset": offset, "limit": 20},
            )
        )
        pages.append(page)
        cursor = page.get("next_offset")
        if cursor is None:
            break
        if type(cursor) is not int or not offset < cursor < len(ids):
            raise click.ClickException("O MCP devolveu uma continuação inválida.")
        offset = cursor
    expected = _checked_digest(page.get("manifest_digest"))
    _validate_pages(ids, pages, expected, operation)
    review = {"approval_ids": ids, "manifest_digest": expected, "pages": pages}
    if page.get("operation_id"):
        review["operation_id"] = page["operation_id"]
    return review


def _reviewed(data):
    data = object_result(data)
    ids = _ids(data.get("approval_ids"))
    expected = _checked_digest(data.get("manifest_digest"))
    _validate_pages(ids, data.get("pages"), expected, data.get("operation_id"))
    return ids, expected


def _phrase(approve, reject, source, review):
    if approve == reject:
        raise click.UsageError("Escolha exatamente uma opção entre --aprovar e --recusar.")
    field = "chat_approval_phrase" if approve else "chat_rejection_phrase"
    expected = review.get(field)
    if not isinstance(expected, str) or not expected:
        raise click.ClickException(
            "A revisão não oferece esta decisão pelo chat. Confira o canal solicitado pelo MCP."
        )
    if dry_run():
        return ""
    if source == "-":
        source = sys.stdin.readline()
    elif source is None:
        if not sys.stdin.isatty():
            raise click.UsageError("Informe a frase recebida do usuário com --frase - por stdin.")
        source = click.prompt("Frase informada pelo usuário", hide_input=True, err=True)
    if source.strip() != expected:
        raise click.UsageError("A frase recebida não corresponde à decisão conferida.")
    return source.strip()


def _decision(command):
    command = click.option(
        "--frase", help="Frase recebida do usuário. Use - para ler da entrada padrão."
    )(command)
    command = click.option("--recusar", is_flag=True)(command)
    return click.option("--aprovar", is_flag=True)(command)


@click.group()
def lote():
    """Submeta registros e confira aprovações em grupos de até 100 itens."""


@lote.command("enviar")
@click.argument("operacao")
@click.argument("entrada", type=_INPUT)
@click.option("--preparar", is_flag=True, help="Solicite apenas prévias, onde disponíveis.")
@click.option(
    "--confirmar", is_flag=True, help="Execute as gravações liberadas e prepare as protegidas."
)
@click.option("--tamanho", type=click.IntRange(1, 100), default=100, show_default=True)
@click.option("--justificativa", help="Motivo de telefone compartilhado no lote de pessoas.")
@receipt_option
def send(operacao, entrada, preparar, confirmar, tamanho, justificativa, recibo):
    """Leia JSON ou JSONL com body, path_parameters e idempotency_key por item.

    Use - para stdin. Sem chave, dados iguais geram a mesma chave. Repetir os
    mesmos dados e chaves permite retomar. A justificativa efetiva de telefone
    integra a chave automática. Confira o recibo antes de alterar a justificativa.
    """
    if preparar and confirmar or (not dry_run() and not preparar and not confirmar):
        raise click.UsageError("Selecione --preparar ou --confirmar.")
    records = rows(entrada)
    emit_batches(
        submit_batches(
            client(),
            operacao,
            records,
            prepare=preparar,
            reason=justificativa,
            size=tamanho,
            receipt=recibo,
        )
    )


@lote.command("revisar")
@click.argument("entrada", type=_INPUT)
@click.option("--grupo", type=click.IntRange(min=1), help="Grupo do recibo, a partir de 1.")
def review(entrada, grupo):
    """Leia um recibo ou lista de IDs e apresente todas as páginas da prévia."""
    ids, operation = _select(read_input(entrada), grupo)
    emit(review_batch(client(), ids, operation))


@lote.command("decidir")
@click.argument("revisao", type=_INPUT)
@_decision
@click.option(
    "--executar", is_flag=True, help="Execute os itens aprovados se o manifesto permitir."
)
def decide(revisao, aprovar, recusar, frase, executar):
    """Após mostrar a prévia integral, use a frase exata do usuário."""
    result = object_result(read_input(revisao))
    ids, expected = _reviewed(result)
    if executar and (
        not aprovar or not all(p.get("execution_available") is True for p in result["pages"])
    ):
        raise click.UsageError("Este manifesto não permite execução com esta decisão.")
    phrase = _phrase(aprovar, recusar, frase, result["pages"][-1])
    _receipt(
        client().call(
            "processa_decide_approval_batch_chat",
            {
                "approval_ids": ids,
                "reviewed_manifest_digest": expected,
                "approve": aprovar,
                "execute_reviewed": executar,
                "user_confirmation": phrase,
            },
        ),
        ids,
        expected,
        approve=aprovar,
        execute=executar,
    )


def _receipt(result, ids, digest, *, approve, execute):
    if dry_run():
        return emit(result)
    error = "O recibo diverge da revisão do lote. Confira o resultado antes de repetir."
    if (
        not isinstance(result, dict)
        or result.get("manifest_digest") != digest
        or result.get("status") != ("approved" if approve else "rejected")
        or type(result.get("count")) is not int
        or result["count"] != len(ids)
        or not isinstance(result.get("approval_ids"), list)
        or not all(isinstance(item, str) for item in result["approval_ids"])
        or sorted(result["approval_ids"]) != sorted(ids)
    ):
        raise Failure(error, 5)
    execution = result.get("execucao")
    if not execute:
        if execution is not None:
            raise Failure(error, 5)
        return emit(result)
    receipts = execution.get("recibos") if isinstance(execution, dict) else None
    if (
        not isinstance(receipts, list)
        or type(execution.get("total")) is not int
        or execution["total"] != len(ids)
        or len(receipts) != len(ids)
        or type(execution.get("concluidos")) is not int
        or any(
            not isinstance(row, dict)
            or row.get("approval_id") != expected
            or row.get("status") not in ("completed", "conflict", "pending", "needs_review")
            for row, expected in zip(receipts, result["approval_ids"], strict=True)
        )
        or execution["concluidos"] != sum(row["status"] == "completed" for row in receipts)
    ):
        raise Failure(error, 5)
    emit(result)
    if execution["concluidos"] != len(ids):
        raise click.exceptions.Exit(1)


@lote.command("retomar")
@click.argument("revisao", type=_INPUT)
@click.option("--confirmar", is_flag=True)
def resume(revisao, confirmar):
    """Recupere recibos ou continue o manifesto já aprovado com execução."""
    require_confirmation(confirmar)
    ids, expected = _reviewed(read_input(revisao))
    _receipt(
        client().call(
            "processa_resume_approval_batch",
            {"approval_ids": ids, "reviewed_manifest_digest": expected},
        ),
        ids,
        expected,
        approve=True,
        execute=True,
    )


@click.group()
def aprovacao():
    """Confira o pedido individual e registre a decisão do usuário."""


@aprovacao.command("consultar")
@click.argument("id", type=click.UUID)
def get_approval(id):
    """Mostre a prévia, o canal de confirmação e a validade deste pedido."""
    emit(client().call("processa_get_approval", {"approval_id": str(id)}))


def _candidate_receipt(pages, manifest):
    """Bind the complete local review to the same approval snapshot as the final proof."""
    incomplete = "A conferência de identidade está incompleta. Consulte todas as páginas novamente."
    if not isinstance(pages, list) or not pages or not isinstance(manifest, dict):
        raise click.UsageError(incomplete)
    total = manifest.get("total_visible")
    expected = manifest.get("review_digest")
    if (
        type(total) is not int
        or total < 1
        or not isinstance(expected, str)
        or not _DIGEST.fullmatch(expected)
    ):
        raise click.UsageError(incomplete)

    clients, cursors = set(), set()
    for index, page in enumerate(pages):
        if (
            not isinstance(page, dict)
            or type(page.get("offset")) is not int
            or page["offset"] != len(clients)
            or type(page.get("total_visible")) is not int
            or page["total_visible"] != total
            or page.get("review_digest") != expected
            or not isinstance(page.get("candidates"), list)
            or not page["candidates"]
        ):
            raise click.UsageError(incomplete)
        for candidate in page["candidates"]:
            if not isinstance(candidate, dict) or not isinstance(candidate.get("client_id"), str):
                raise click.UsageError(incomplete)
            identifier = uuid_string(candidate["client_id"])
            if identifier in clients or identifier != candidate["client_id"]:
                raise click.UsageError(incomplete)
            clients.add(identifier)

        last = index == len(pages) - 1
        cursor = page.get("next_cursor")
        token = page.get("completed_review_token")
        if last:
            if (
                len(clients) != total
                or "next_cursor" not in page
                or cursor is not None
                or not isinstance(token, str)
                or not token.strip()
                or token in cursors
            ):
                raise click.UsageError(incomplete)
        elif (
            len(clients) >= total
            or not isinstance(cursor, str)
            or not cursor.strip()
            or cursor in cursors
            or token is not None
        ):
            raise click.UsageError(incomplete)
        else:
            cursors.add(cursor)
    return token


@aprovacao.command("candidatos")
@click.argument("id", type=click.UUID)
def candidates(id):
    """Apresente todas as páginas da conferência de identidade individual."""
    mcp, pages, seen = client(), [], set()
    args = {"approval_id": str(id)}
    while True:
        page = object_result(mcp.call("listar_candidatos_da_conferencia", args))
        pages.append(page)
        cursor = page.get("next_cursor")
        if not cursor:
            break
        if not isinstance(cursor, str) or cursor in seen or len(pages) >= 10000:
            raise click.ClickException("A paginação de candidatos está inválida.")
        seen.add(cursor)
        args = {"approval_id": str(id), "cursor_token": cursor}
    if dry_run():
        return emit(pages[0])
    _candidate_receipt(pages, pages[0])
    emit({"approval_id": str(id), "pages": pages})


@aprovacao.command("decidir")
@click.argument("revisao", type=_INPUT)
@_decision
@click.option(
    "--candidatos", type=_INPUT, help="Resposta completa da conferência de identidade, se exigida."
)
def decide_one(revisao, aprovar, recusar, frase, candidatos):
    """Decida a solicitação revisada. A execução individual é uma etapa separada."""
    result = object_result(read_input(revisao))
    if result.get("status") != "pending":
        raise click.UsageError("A solicitação não está pendente.")
    identifier = uuid_string(result.get("id"))
    args = {
        "approval_id": identifier,
        "approve": aprovar,
        "reviewed_payload_digest": _checked_digest(result.get("payload_digest")),
    }
    preview = result.get("payload_preview")
    manifest = preview.get("client_identity_review") if isinstance(preview, dict) else None
    paged = isinstance(manifest, dict) and manifest.get("paged") is True
    if candidatos:
        proof = object_result(read_input(candidatos))
        if proof.get("approval_id") != identifier or not paged:
            raise click.UsageError("A conferência de candidatos não corresponde a esta aprovação.")
        args["identity_review_receipt"] = _candidate_receipt(proof.get("pages"), manifest)
    elif aprovar and (paged or result.get("identity_review_pagination")):
        raise click.UsageError("Informe --candidatos após conferir todas as páginas de identidade.")
    args["user_confirmation"] = _phrase(aprovar, recusar, frase, result)
    emit(client().call("processa_decide_approval_chat", args))


def register(group: click.Group):
    from .batches_history import historico

    for item in (lote, aprovacao, historico):
        group.add_command(item)
