"""Shared output contract for assembled, private files."""

import hashlib
import io
from pathlib import Path

import click

from .core.contracts import validate_inputs
from .core.mcp import Failure
from .terminal.hosted_mcp_access import private_output


def destination(fn):
    return click.option(
        "--saida",
        required=True,
        type=click.Path(path_type=Path, dir_okay=False),
        help="Novo arquivo privado. O CLI não sobrescreve arquivos.",
    )(fn)


def plan(obj, path, name, args):
    validate_inputs(name, args)
    if path == Path("-") or path.exists() or path.is_symlink() or not path.parent.is_dir():
        raise click.UsageError("Escolha um arquivo novo em uma pasta existente.")
    if obj["dry_run"]:
        obj["emit"](
            {
                "simulacao": True,
                "ferramenta": name,
                "saida": str(path),
                "permissoes_verificadas": False,
            }
        )
        return False
    return True


def require(condition, message):
    if not condition:
        raise Failure(message, 4)


def publish(obj, path, content, **meta):
    source = io.BytesIO(content) if isinstance(content, (bytes, bytearray)) else content
    source.seek(0)
    digest = hashlib.sha256()
    total = 0
    with private_output(path) as out:
        while chunk := source.read(65536):
            out.write(chunk)
            digest.update(chunk)
            total += len(chunk)
    obj["emit"]({"arquivo": str(path), "bytes": total, "sha256": digest.hexdigest(), **meta})
