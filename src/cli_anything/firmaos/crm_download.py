"""Reassemble private CRM originals from the version selected in a checklist or package."""

import base64
import binascii
import hashlib
import re
from uuid import UUID

import click

from .core.mcp import Failure
from .core.parameters import read_json
from .export_files import destination, plan, publish, require

_BAD = "O vínculo, a versão, o tamanho ou a integridade do arquivo do CRM não confere."
_BLOCK = 65536
_REF = click.option(
    "--vinculo",
    required=True,
    help="JSON, @arquivo ou - com case_id, conversation_id, channel_id e service_id.",
)


def _match(rows, ids):
    require(isinstance(rows, list), _BAD)
    matches = [
        row
        for row in rows
        if isinstance(row, dict) and all(row.get(k) == v for k, v in ids.items())
    ]
    require(len(matches) == 1, _BAD)
    return matches[0]


def _assemble(fetch, item, identity, limit):
    size = item.get("byte_size")
    digest = item.get("sha256")
    require(
        type(size) is int
        and 1 <= size <= limit
        and isinstance(digest, str)
        and re.fullmatch("[a-f0-9]{64}", digest),
        _BAD,
    )
    expected = {**identity, "sha256": digest, "byte_size": size}
    data = bytearray()
    while len(data) < size:
        offset = len(data)
        length = min(_BLOCK, size - offset)
        part = fetch(offset, length)
        require(
            isinstance(part, dict)
            and type(part.get("offset")) is int
            and part["offset"] == offset
            and type(part.get("byte_size")) is int
            and all(part.get(k) == v for k, v in expected.items()),
            _BAD,
        )
        encoded = part.get("content_base64")
        require(isinstance(encoded, str) and 0 < len(encoded) <= 4 * ((length + 2) // 3), _BAD)
        try:
            block = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise Failure(_BAD, 4) from None
        require(0 < len(block) <= length, _BAD)
        data.extend(block)
        nxt = part.get("next_offset", -1)
        require(nxt is None if len(data) == size else type(nxt) is int and nxt == len(data), _BAD)
    require(hashlib.sha256(data).hexdigest() == digest, _BAD)
    if identity["mime_type"] == "application/pdf":
        require(data.startswith(b"%PDF-"), _BAD)
    return data


def _lookup(obj, path, vinculo, package=None):
    ref = read_json(vinculo, obj=True)
    for key in ("case_id", "conversation_id", "channel_id", "participant_id"):
        if key in ref and ref[key] is not None:
            try:
                ref[key] = str(UUID(str(ref[key])))
            except ValueError:
                raise click.UsageError(f"UUID inválido em {key}.") from None
    if package:
        if "package_id" in ref:
            raise click.UsageError("Informe o pacote apenas no argumento PACOTE.")
        name, key = "consultar_pacote_crm", "consulta"
        ref["package_id"] = package
    else:
        name, key = "consultar_checklist_crm", "vinculo"
    args = {key: ref}
    if not plan(obj, path, name, args):
        return None
    view = obj["client"]().call(name, args)
    require(
        isinstance(view, dict)
        and all(
            view.get(k) == v
            for k, v in ref.items()
            if k not in ("participant_id", "package_id") and v is not None
        ),
        _BAD,
    )
    return ref, view


@click.command("baixar-documento")
@click.argument("versao", type=click.UUID)
@_REF
@destination
@click.pass_obj
def document(obj, versao, vinculo, saida):
    """Salve o original de uma versão disponível no checklist do CRM."""
    result = _lookup(obj, saida, vinculo)
    if result is None:
        return
    ref, view = result
    keys = {"version_id": str(versao)}
    if ref.get("participant_id"):
        keys["participant_id"] = ref["participant_id"]
    item = _match(view.get("items"), keys)
    require(
        item.get("available") is True
        and all(isinstance(item.get(k), str) and item[k] for k in ("filename", "mime_type")),
        _BAD,
    )

    def fetch(offset, length):
        return obj["client"]().call(
            "baixar_documento_crm",
            {"vinculo": ref, "version_id": str(versao), "offset": offset, "length": length},
        )

    content = _assemble(
        fetch, item, {k: item[k] for k in ("version_id", "filename", "mime_type")}, 8 << 20
    )
    publish(obj, saida, content, version_id=str(versao))


@click.command("baixar-componente")
@click.argument("pacote", type=click.UUID)
@click.argument("componente", type=click.UUID)
@_REF
@destination
@click.pass_obj
def component(obj, pacote, componente, vinculo, saida):
    """Salve um componente PDF de um pacote específico do CRM."""
    result = _lookup(obj, saida, vinculo, str(pacote))
    if result is None:
        return
    ref, view = result
    current = view.get("current")
    require(isinstance(current, dict) and current.get("package_id") == str(pacote), _BAD)
    item = _match(current.get("components"), {"component_id": str(componente)})
    ids = {"package_id": str(pacote), "component_id": str(componente)}

    def fetch(offset, length):
        return obj["client"]().call(
            "baixar_componente_pacote_crm",
            {"consulta": {**ref, **ids, "offset": offset, "length": length}},
        )

    data = _assemble(fetch, item, {**ids, "mime_type": "application/pdf"}, 1 << 20)
    publish(obj, saida, data, **ids)
