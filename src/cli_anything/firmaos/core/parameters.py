"""Command input, local validation and human/JSON output."""

import json
import math
import re
import sys
from pathlib import Path

import click

from .mcp import Failure, has_history_link


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise click.UsageError(f"Chave repetida no JSON: {key}")
        result[key] = value
    return result


def reject_number(value):
    raise ValueError("Número inválido")


def _finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Número inválido")
    return result


def read_json(value, *, obj=False):
    if value is None:
        return {} if obj else None
    try:
        if value == "-":
            value = sys.stdin.read()
        elif value.startswith("@"):
            value = Path(value[1:]).read_text(encoding="utf-8-sig")
        result = json.loads(
            value, object_pairs_hook=unique, parse_constant=reject_number, parse_float=_finite_float
        )
    except (OSError, ValueError, RecursionError) as exc:
        raise click.UsageError(
            "JSON inválido ou arquivo indisponível. Use JSON, @arquivo.json ou - para stdin."
        ) from exc
    if obj and not isinstance(result, dict):
        raise click.UsageError("Informe um objeto JSON.")
    return result


def assign(data, key, value):
    if not key or key in data:
        raise click.UsageError(f"Nome de campo ausente ou repetido: {key}")
    data[key] = value


def fields(values, initial=None):
    result = {} if initial is None else dict(initial)
    for pair in values:
        key, sep, value = pair.partition("=")
        if not sep:
            raise click.UsageError("Use campo=texto ou campo:=JSON para valores tipados.")
        if key.endswith(":"):
            key = key[:-1]
            value = read_json(value)
        assign(result, key, value)
    return result


def emit(value, *, machine=False):
    if has_history_link(value):
        raise Failure(
            "Resposta privada ocultada. Use firmaos historico link ORIGEM --saida link.json.",
            4,
        )
    if (
        not machine
        and isinstance(value, list)
        and value
        and all(isinstance(v, dict) for v in value)
    ):
        columns = list(value[0])
        if (
            len(columns) <= 5
            and all(list(v) == columns for v in value)
            and all(
                isinstance(x, (str, int, float, bool, type(None)))
                for v in value
                for x in v.values()
            )
        ):
            from rich.console import Console
            from rich.table import Table
            from rich.text import Text

            table = Table(*columns, expand=False, show_lines=False)
            for item in value:
                table.add_row(
                    *(Text("".join(ch for ch in str(x) if ch.isprintable())) for x in item.values())
                )
            Console(file=sys.stdout, highlight=False, markup=False).print(table)
            return
    if not machine and isinstance(value, str):
        click.echo("".join(c for c in value if c.isprintable() or c in "\n\t"))
    else:
        click.echo(
            json.dumps(
                value,
                ensure_ascii=False,
                indent=None if machine else 2,
                allow_nan=False,
                default=str,
            )
        )


def writing(spec):
    return (spec.get("annotations") or {}).get("readOnlyHint") is not True


def check_write(spec, confirmed):
    if writing(spec) and not confirmed:
        raise Failure(
            "A ferramenta pode alterar dados. Confira o contrato e use --confirmar. "
            "A aprovação exigida pelo servidor continua obrigatória.",
            2,
        )


_PRIVATE = re.compile(
    r"(?:password|passphrase|secret|ticket|token|api[_-]?key|access[_-]?key|authorization|"
    r"credential|private[_-]?key|senha|user[_-]?confirmation|(?:signed|upload)[_-]?url|base64|cookie|"
    r"access[_-]?code|approval[_-]?code|identity[_-]?review[_-]?receipt|activation[_-]?url|"
    r"chat[_-]?(?:approval|rejection)[_-]?phrase)",
    re.IGNORECASE,
)


def preview(value):
    """Never print credentials, approval material or file contents in a local preview."""
    if isinstance(value, dict):
        return {
            k: ("[privado]" if _PRIVATE.search(k) and not isinstance(v, bool) else preview(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [preview(i) for i in value]
    return value
