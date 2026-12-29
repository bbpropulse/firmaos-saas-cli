"""Stage a validated JSONL file for review. Never activates or runs a plan."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import click
import httpx

from .core.mcp import Failure
from .core.parameters import reject_number, unique
from .terminal import hosted_mcp_access as access

_FILE = click.Path(path_type=Path, dir_okay=False)
_MAX_BYTES = 1 << 30
_MAX_LINE = 8 << 20
# Keep in sync with history_pages in timeline/migration_schemas.py.
_MAX_CANONICAL_ROW = _MAX_LINE - 4096
_PAGE_BYTES = 53_000
_URL = access._DEFAULT_ORIGIN + "/api/v1/office/timeline/hosted/migrations/upload"
_APP = "https://app.firmaos.com.br"
_BAD_LINK = "Use o link de histórico original do FirmaOS, privado e do mesmo escritório."


def _read_link(path):
    try:
        if not path:
            return access.private_input("Link privado de histórico", 4096)
        fd = access.open_input(path, private=True)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 16384:
                raise ValueError
            text = f.read(16385).decode().strip()
        return json.loads(text, object_pairs_hook=unique) if text.startswith("{") else text
    except (OSError, ValueError, click.UsageError, RecursionError):
        raise click.UsageError(
            "Informe um link privado em entrada oculta ou arquivo pessoal 0600."
        ) from None


def _link(data, office=None, source=None):
    try:
        meta = data if isinstance(data, dict) else {}
        value = meta.get("upload_url", data)
        if not isinstance(value, str) or len(value) > 4096 or any(ord(c) < 33 for c in value):
            raise ValueError
        parts = urlsplit(value)
        if (
            parts.scheme + "://" + parts.netloc != _APP
            or parts.path != "/mcp/historico"
            or parts.query
            or not value.isascii()
        ):
            raise ValueError
        fields = parse_qs(parts.fragment, max_num_fields=2, strict_parsing=True)
        if set(fields) != {"office", "request"}:
            raise ValueError
        target = str(UUID(fields["office"][0]))
        ticket = fields["request"][0]
        if (
            not re.fullmatch(r"fmos_private_[A-Za-z0-9_-]+={0,2}", ticket)
            or len(ticket) > 2048
            or (office and str(office) != target)
            or str(meta.get("office_id", target)) != target
            or (source and source != meta.get("source_system"))
        ):
            raise ValueError
        migration = str(UUID(meta["migration_id"])) if meta else None
        return target, ticket, migration, meta.get("source_system")
    except (ValueError, TypeError, KeyError, AttributeError):
        raise click.UsageError(_BAD_LINK) from None


def _snapshot(path, stream):
    from .batch_validation import validate_history_row

    digest = hashlib.sha256()
    counts = Counter()
    seen = set()
    batches = page_bytes = page_rows = 0
    if path.suffix.lower() != ".jsonl":
        raise click.UsageError("Escolha um arquivo JSONL.")
    fd = access.open_input(path)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_BYTES:
            raise click.UsageError("Use um arquivo JSONL regular de 1 byte a 1 GiB.")
        while line := src.readline(_MAX_LINE + 1):
            i = len(seen) + 1
            if i > 1000000 or len(line) > _MAX_LINE or stream.tell() + len(line) > _MAX_BYTES:
                raise click.UsageError(f"Limite do manifesto excedido na linha {i}.")
            try:
                row = json.loads(
                    line.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject_number
                )
                if not isinstance(row, dict):
                    raise TypeError
            except (TypeError, ValueError, RecursionError, click.UsageError):
                raise click.UsageError(f"JSONL inválido na linha {i}.") from None
            clean = validate_history_row(row, i)
            canonical = len(json.dumps(clean, ensure_ascii=False, separators=(",", ":")).encode())
            if canonical > _MAX_CANONICAL_ROW:
                raise click.UsageError(f"Registro extenso demais na linha {i} após normalização.")
            if not page_rows or page_rows == 500 or page_bytes + canonical + 1 > _PAGE_BYTES:
                batches += 1
                if batches > 50_000:
                    raise click.UsageError("O histórico excede 50 mil lotes. Separe por período.")
                page_bytes = page_rows = 0
            page_rows += 1
            page_bytes += canonical + 1
            key = clean["kind"], clean["external_id"]
            if key in seen:
                raise click.UsageError(f"Identificador externo repetido na linha {i}.")
            seen.add(key)
            counts[key[0]] += 1
            digest.update(line)
            stream.write(line)
        if info.st_mtime_ns != os.fstat(fd).st_mtime_ns or stream.tell() != info.st_size:
            raise click.UsageError("O arquivo mudou durante a validação.")
    stream.seek(0)
    return {
        "file_sha256": digest.hexdigest(),
        "bytes": info.st_size,
        "total_rows": len(seen),
        "total_batches": batches,
        "movement_count": counts["movement"],
        "publication_count": counts["publication"],
    }


def _receipt(response, local, office, migration, source):
    if response.status_code != 200:
        raise Failure(
            f"Envio não confirmado (HTTP {response.status_code}). Confira a sessão, o link e o manifesto antes de repetir.",
            3 if response.status_code in (401, 403) else 4,
        )
    try:
        data = response.json()
        plan = data["plan"]
        identifier = str(UUID(plan["migration_id"]))
        batches = plan["total_batches"]
        origin = plan["source_system"]
        if (
            office != plan["office_id"]
            or (migration and migration != identifier)
            or not isinstance(origin, str)
            or not 1 <= len(origin.strip()) <= 100
            or (source and source != origin)
            or data["file_sha256"] != local["file_sha256"]
            or not re.fullmatch(r"[0-9a-f]{64}", plan["root_sha256"])
            or type(batches) is not int
            or not 1 <= batches <= 50000
            or not batches <= local["total_rows"] <= 500 * batches
            or any(
                type(plan[k]) is not int or plan[k] != local[k]
                for k in ("total_rows", "total_batches", "movement_count", "publication_count")
            )
        ):
            raise ValueError
    except (KeyError, TypeError, AttributeError, ValueError):
        raise Failure(
            "Recibo do histórico divergente. Confira o manifesto antes de repetir.", 5
        ) from None
    return {
        **local,
        "migration_id": identifier,
        "office_id": office,
        "source_system": origin,
        "root_sha256": plan["root_sha256"],
        "total_batches": batches,
        "estado": "aguardando_revisao",
    }


@click.command("enviar")
@click.argument("arquivo", type=_FILE)
@click.option("--sessao", type=_FILE, help="Arquivo de sessão pessoal da mesma conta do MCP.")
@click.option("--escritorio", type=click.UUID, help="Exija que o link pertença a este UUID.")
@click.option(
    "--origem", help="Solicite o link à conexão OAuth do escritório após validar o arquivo."
)
@click.option("--link-arquivo", type=_FILE, help="Arquivo 0600 criado por historico link --saida.")
@click.option("--confirmar", is_flag=True)
@click.pass_obj
def send_manifest(obj, arquivo, sessao, escritorio, origem, link_arquivo, confirmar):
    """Envie o JSONL para conferência, sem aprovar ou importar registros.

    Sem --origem ou --link-arquivo, cole o link privado na entrada oculta.
    A simulação valida o arquivo inteiro localmente sem consumir o link.
    """
    from .native_session import read_session

    if obj.get("credential"):
        raise click.UsageError("Use a sessão pessoal do usuário. Para solicitar o link use OAuth.")
    if origem is not None:
        origem = origem.strip()
        if link_arquivo or not 1 <= len(origem) <= 100 or "\x00" in origem:
            raise click.UsageError("Escolha --origem com 1 a 100 caracteres ou --link-arquivo.")
    if not obj["dry_run"] and not (confirmar and sessao):
        raise click.UsageError("Envie o manifesto com --sessao ARQUIVO e --confirmar.")
    with tempfile.TemporaryFile("w+b") as snapshot:
        local = _snapshot(arquivo, snapshot)
        if obj["dry_run"]:
            return obj["emit"]({"simulacao": True, **local})
        token = read_session(sessao)
        if origem:
            raw = obj["client"]().call("preparar_envio_historico", {"source_system": origem})
        else:
            if not link_arquivo and not click.get_text_stream("stdin").isatty():
                raise click.UsageError("Use --origem ou --link-arquivo em execução não interativa.")
            raw = _read_link(link_arquivo)
        office, ticket, migration, source = _link(raw, escritorio, origem)
        headers = {
            "Authorization": "Bearer " + token,
            "X-Office-Id": office,
            "X-Migration-Ticket": ticket,
            "Content-Type": "application/x-ndjson",
            "Content-Length": str(local["bytes"]),
        }
        try:
            with httpx.Client(
                trust_env=False, follow_redirects=False, timeout=httpx.Timeout(900, connect=15)
            ) as http:
                result = http.put(_URL, headers=headers, content=snapshot)
            output = _receipt(result, local, office, migration, source)
        except (Failure, httpx.HTTPError, OSError) as exc:
            info = (
                str(exc)
                if isinstance(exc, Failure)
                else "Envio interrompido. Confira o manifesto antes de repetir."
            )
            if migration:
                info += f" Use firmaos historico manifesto {migration}."
            raise Failure(info, getattr(exc, "exit_code", 5)) from None
        obj["emit"](output)
