"""Validate single-use private API replies before committing their output file."""

import json
import re
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import UUID

import click
import httpx

from .core.mcp import Failure
from .core.parameters import reject_number, unique
from .native_originals import _HOST

_TICKET = "/api/v1/office/hosted-deliveries/{request_id}/ticket"
_DOCUMENT = "/api/v1/office/documents/uploads/prepare"
_PORTAL = "/api/v1/hosted-client-portal/{slug}/document-request-items/{item_id}/uploads/prepare"
RECEIPTS = {_TICKET, _DOCUMENT, _PORTAL}
_MAX = 32768
_UPLOAD = "/storage/v1/object/upload/sign/documents/"


def _object(response):
    if (
        response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
        or "content-range" in response.headers
    ):
        raise ValueError
    raw = bytearray()
    for chunk in response.iter_bytes():
        if len(raw) + len(chunk) > _MAX:
            raise ValueError
        raw.extend(chunk)
    length = response.headers.get("content-length")
    if (
        length is not None
        and response.headers.get("content-encoding", "identity").lower() == "identity"
        and length != str(len(raw))
    ):
        raise ValueError
    data = json.loads(raw.decode(), object_pairs_hook=unique, parse_constant=reject_number)
    if not isinstance(data, dict):
        raise TypeError
    return data, raw


def _validate_reservation(path, data, body):
    name = data["storage_path"]
    upload_id = data["upload_id"]
    seconds = data["expires_in"]
    size = data["max_file_size_bytes"]
    url = data["upload_url"]
    if (
        any(
            not isinstance(value, str) or not value.isascii() or not value.isprintable()
            for value in (name, upload_id, url)
        )
        or str(UUID(upload_id)) != upload_id
        or data["bucket"] != "documents"
        or type(size) is not int
        or not 0 < size <= 50 * 1024**2
        or type(seconds) is not int
        or not 0 < seconds <= 900
        or (
            path == _DOCUMENT
            and (data.get("upload_method") != "PUT" or seconds != body.get("expires_in", 900))
        )
        or not url.startswith("https://" + _HOST + _UPLOAD)
    ):
        raise ValueError
    # Bind the signed URL to the same upload, storage key and (when supplied) client.
    owner, office, client, job, folder, filename = name.split("/")
    parsed = urlsplit(url)
    if (
        str(UUID(owner)) != owner
        or office != "office"
        or job != upload_id
        or folder != "input"
        or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]*", filename)
        or (client != "no-client" and str(UUID(client)) != client)
        or (path == _PORTAL and client == "no-client")
        or (body.get("client_id") and UUID(client) != UUID(body["client_id"]))
        or parsed.netloc != _HOST
        or parsed.fragment
        or unquote(parsed.path, errors="strict") != _UPLOAD + name
        or len(parse_qs(parsed.query).get("token", [])) != 1
    ):
        raise ValueError


_INVALID = (click.UsageError, KeyError, ValueError, TypeError, RecursionError, httpx.HTTPError)


def save(path, response, body, target):
    try:
        if response.status_code != (200 if path == _TICKET else 201):
            raise ValueError
        data, raw = _object(response)
        if path == _TICKET:
            if not re.fullmatch(r"fmos_delivery_[A-Za-z0-9_-]{43}", data["ticket"]):
                raise ValueError
        else:
            _validate_reservation(path, data, body)
    except _INVALID:
        raise Failure(
            "Resposta privada inválida ou incompleta. Confira a emissão ou reserva antes de repetir.",
            4,
        ) from None
    target.write(raw)
    return {}


def client_conflict(method, path, response):
    """Only expose known domain codes and fixed advice. Never echo the private payload."""
    if (method, path) not in {
        ("POST", "/api/v1/office/clients"),
        ("PUT", "/api/v1/office/clients/{client_id}"),
    }:
        return
    try:
        data, _ = _object(response)
        detail = data.get("detail")
        code = detail.get("code") if isinstance(detail, dict) else None
    except _INVALID:
        return
    if code == "duplicate_person":
        raise Failure(
            "HTTP 409 (duplicate_person). Confira a ficha com o mesmo CPF ou CNPJ antes de continuar.",
            4,
        )
    if code == "client_identity_review_required":
        raise Failure(
            "HTTP 409 (client_identity_review_required). Confira as correspondências em "
            "POST /api/v1/office/clients/identity-review antes de cadastrar ou alterar a pessoa.",
            4,
        )
