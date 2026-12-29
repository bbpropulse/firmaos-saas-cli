"""Create files matching the exports assembled by the FirmaOS web client."""

import json
import re
import tempfile
from datetime import datetime
from uuid import UUID

import click

from . import crm_csv, crm_download
from .core.parameters import read_json
from .export_files import destination, plan, publish, require

_PAGE = (
    "A ordem, o total ou a continuidade do relatório mudou. Consulte os filtros e tente novamente."
)
_RECEIPT = "O pedido não tem um recibo de entrega completo e verificável."


@click.group("exportar")
def exports():
    """Salve relatórios e recibos privados usando as permissões do escritório."""


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _records(client, name, args, out):
    total = None
    seen = set()
    while True:
        page = client.call(name, {**args, "offset": len(seen)})
        require(
            isinstance(page, dict)
            and type(page.get("total")) is int
            and page["total"] >= 0
            and isinstance(page.get("items"), list)
            and len(page["items"]) <= args["limit"],
            _PAGE,
        )
        if total is None:
            total = page["total"]
        require(total == page["total"] and page.get("offset", len(seen)) == len(seen), _PAGE)
        for row in page["items"]:
            require(isinstance(row, dict) and isinstance(row.get("record_id"), str), _PAGE)
            try:
                key = str(UUID(row["record_id"]))
            except ValueError:
                key = None
            require(
                key and key not in seen and len(seen) < total and args.get("record_id", key) == key,
                _PAGE,
            )
            if seen:
                out.write(b",")
            out.write(_encoded(row))
            seen.add(key)
        cursor = page.get("next_offset", -1)
        if cursor is None:
            require(len(seen) == total, _PAGE)
            return total
        require(type(cursor) is int and cursor == len(seen) < total and page["items"], _PAGE)


@exports.command("campos-importados")
@click.argument("target", type=click.Choice(["tasks", "processes"]))
@click.option("--registro", "record_id", type=click.UUID)
@click.option("--lote", "batch_id", type=click.UUID)
@click.option("--origem", "source_id")
@click.option("--campo", "field_name")
@click.option("--valor", "value")
@destination
@click.pass_obj
def fields(obj, target, saida, **options):
    """Reúna todas as páginas do relatório de conferência em JSON."""
    filters = {"target": target, **{k: str(v) for k, v in options.items() if v is not None}}
    for k, limit in (("source_id", 512), ("field_name", 200), ("value", 512)):
        if k in filters and not (int(k != "value") <= len(filters[k]) <= limit):
            raise click.UsageError(f"Tamanho inválido do filtro {k}. Limite de {limit} caracteres.")
    name = "consultar_campos_importados"
    args = {**filters, "limit": 100, "offset": 0}
    if not plan(obj, saida, name, args):
        return
    with tempfile.TemporaryFile() as out:
        out.write(b'{"filters":' + _encoded(filters) + b',"records":[')
        total = _records(obj["client"](), name, args, out)
        out.write(b"]}")
        publish(obj, saida, out, total=total)


@exports.command("transcricao")
@click.argument("reuniao", type=click.UUID)
@destination
@click.pass_obj
def transcript(obj, reuniao, saida):
    """Salve a transcrição original da reunião em texto UTF-8."""
    name = "consultar_transcricao_da_reuniao"
    args = {"reuniao_id": str(reuniao)}
    if not plan(obj, saida, name, args):
        return
    result = obj["client"]().call(name, args)
    require(
        isinstance(result, dict)
        and result.get("id") == str(reuniao)
        and isinstance(result.get("text"), str)
        and result["text"].strip(),
        "Transcrição ausente ou de outra reunião.",
    )
    publish(obj, saida, result["text"].encode())


def _date(value):
    try:
        return (
            isinstance(value, str)
            and value.isprintable()
            and datetime.fromisoformat(value).tzinfo is not None
        )
    except ValueError:
        return False


@exports.command("recibo-saida")
@click.argument("pedido", type=click.UUID)
@destination
@click.pass_obj
def receipt(obj, pedido, saida):
    """Salve o recibo de conferência da entrega em texto UTF-8."""
    name = "consultar_exportacoes_escritorio"
    args = {"request_id": str(pedido)}
    if not plan(obj, saida, name, args):
        return
    result = obj["client"]().call(name, args)
    require(
        isinstance(result, dict)
        and isinstance(result.get("requests"), list)
        and len(result["requests"]) == 1,
        _RECEIPT,
    )
    row = result["requests"][0]
    require(
        isinstance(row, dict)
        and row.get("id") == str(pedido)
        and type(row.get("size_bytes")) is int
        and row["size_bytes"] > 0
        and all(_date(row.get(key)) for key in ("published_at", "expires_at"))
        and all(
            isinstance(row.get(key), str) and re.fullmatch("[0-9a-f]{64}", row[key])
            for key in ("sha256", "manifest_sha256")
        )
        and isinstance(row.get("source_commit"), str)
        and re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", row["source_commit"]),
        _RECEIPT,
    )
    text = "\n".join(
        [
            "FirmaOS · Recibo de conferência da entrega",
            f"Pedido {pedido}",
            f"Publicação {row['published_at']}",
            f"Prazo de download {row['expires_at']}",
            f"Tamanho do pacote {row['size_bytes']} bytes",
            f"SHA-256 de firmaos-entrega.zip {row['sha256']}",
            f"SHA-256 de delivery.json {row['manifest_sha256']}",
            f"Versão do código {row['source_commit']}",
            "",
            "Compare os hashes antes de extrair os arquivos. As instruções de instalação e restauração",
            "estão em docs/gerais/entrega-instalacao-propria.md dentro de source.zip.",
            "",
        ]
    )
    publish(obj, saida, text.encode())


@exports.command("funil-crm")
@click.option(
    "--consulta", help="Filtros e página em JSON, @arquivo ou -. O padrão é a primeira página."
)
@destination
@click.pass_obj
def pipeline(obj, consulta, saida):
    """Exporte uma página do funil em CSV UTF-8, com a mesma marca da interface."""
    save_pipeline(obj, {"consulta": read_json(consulta, obj=True)}, saida)


def save_pipeline(obj, args, saida):
    name = "exportar_funil_crm"
    query = args.get("consulta")
    if not isinstance(query, dict) or set(args) != {"consulta"}:
        raise click.UsageError(
            "Use exclusivamente o objeto consulta ou firmaos exportar funil-crm --consulta @filtros.json."
        )

    for prefix in ("task", "created"):
        start, end = query.get(prefix + "_from"), query.get(prefix + "_to")
        if isinstance(start, str) and isinstance(end, str) and start > end:
            raise click.UsageError("O início do período deve anteceder o final.")
    if not plan(obj, saida, name, args):
        return
    data, meta = crm_csv.pipeline_page(obj["client"]().call(name, args), query)
    publish(obj, saida, data, **meta)


def register(group):
    group.add_command(exports)
    for command in (crm_download.document, crm_download.component):
        group.commands["crm"].add_command(command)
