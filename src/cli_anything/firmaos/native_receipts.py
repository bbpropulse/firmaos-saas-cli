"""Validate single-use private API replies before committing their output file."""

import json
import re
from pathlib import PurePosixPath
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import UUID

import click
import httpx

from .core.contracts import format_checker
from .core.mcp import Failure
from .core.parameters import reject_number, unique
from .native_originals import _HOST

_TICKET = "/api/v1/office/hosted-deliveries/{request_id}/ticket"
_DOCUMENT = "/api/v1/office/documents/uploads/prepare"
_PORTAL = "/api/v1/hosted-client-portal/{slug}/document-request-items/{item_id}/uploads/prepare"
RECEIPTS = {_TICKET, _DOCUMENT, _PORTAL}
_MAX = 32768
_UPLOAD = "/storage/v1/object/upload/sign/documents/"


_PORTAL_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png"}
_GED_EXTENSIONS = _PORTAL_EXTENSIONS | {
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".txt",
    ".csv",
    ".md",
    ".gif",
    ".webp",
    ".zip",
    ".rar",
}


def check_upload(path, body):
    """Validate the raw request before reading credentials or making a reservation."""
    if path not in (_DOCUMENT, _PORTAL):
        return
    name = body["filename"].strip()
    file = PurePosixPath(name)
    if not name or file.name != name or "\\" in name or not name.isprintable():
        raise click.UsageError("Informe filename com um nome de arquivo simples, sem caminho.")
    if path == _PORTAL and file.suffix.lower() not in _PORTAL_EXTENSIONS:
        raise click.UsageError("No Portal, use um arquivo PDF, JPG ou PNG.")
    if path == _DOCUMENT:
        if file.suffix.lower() not in _GED_EXTENSIONS:
            raise click.UsageError("O formato do arquivo não é aceito no GED.")
        if body.get("client_id") is not None:
            try:
                UUID(body["client_id"])
            except ValueError:
                raise click.UsageError("Informe um UUID válido em client_id.") from None


def _storage_name(filename):
    """Match StorageService.upload_destination, including PDF case normalization."""
    name = filename.strip()
    pdf = name.lower().endswith(".pdf")
    if pdf:
        name = name[:-4].strip()
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", name).strip("-._") or "document"
    if pdf and not slug.endswith(".pdf"):
        slug += ".pdf"
    return slug


def _object(response, *, limit=_MAX):
    if (
        response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
        or "content-range" in response.headers
    ):
        raise ValueError
    raw = bytearray()
    for chunk in response.iter_bytes():
        if len(raw) + len(chunk) > limit:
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
    # Only the Portal derives the client from the account instead of the request.
    owner, office, client, job, folder, filename = name.split("/")
    expected_client = str(UUID(body["client_id"])) if body.get("client_id") else "no-client"
    parsed = urlsplit(url)
    if (
        str(UUID(owner)) != owner
        or office != "office"
        or job != upload_id
        or folder != "input"
        or filename != _storage_name(body["filename"])
        or (client != "no-client" and str(UUID(client)) != client)
        or (path == _PORTAL and client == "no-client")
        or (path == _DOCUMENT and client != expected_client)
        or parsed.netloc != _HOST
        or parsed.fragment
        or unquote(parsed.path, errors="strict") != _UPLOAD + name
        or len(parse_qs(parsed.query).get("token", [])) != 1
    ):
        raise ValueError


_INVALID = (click.UsageError, KeyError, ValueError, TypeError, RecursionError, httpx.HTTPError)


def note(response, body, target):
    """Confirm the note and its links before publishing any local receipt."""
    try:
        if response.status_code != 201:
            raise ValueError
        # Up to 20,000 Unicode characters, including escaped surrogate pairs.
        data, raw = _object(response, limit=256 * 1024)
        for key in ("id", "user_id", "client_id"):
            value = data[key]
            if not isinstance(value, str) or str(UUID(value)) != value:
                raise ValueError
        # A process-only request derives the client from the named process.
        expected_process = str(UUID(body["process_id"])) if body.get("process_id") else None
        if data["process_id"] != expected_process:
            raise ValueError
        if body.get("client_id") and data["client_id"] != str(UUID(body["client_id"])):
            raise ValueError
        for key in ("created_at", "updated_at"):
            if not isinstance(data[key], str) or not format_checker().conforms(
                data[key], "date-time"
            ):
                raise ValueError
        if (
            data["title"] != body["title"].strip()
            or data["content"] != body["content"]
            or data["is_pinned"] is not body.get("is_pinned", False)
            or data["note_type"] != body.get("note_type", "general")
            or any(
                data.get(k) is not None and not isinstance(data[k], str)
                for k in ("client_name", "process_number")
            )
        ):
            raise ValueError
    except _INVALID:
        raise Failure(
            "Resultado incerto ao criar a nota. Consulte as notas do cliente ou processo antes de repetir.",
            5,
        ) from None
    if target is not None:
        target.write(raw)
        return {}
    return data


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
