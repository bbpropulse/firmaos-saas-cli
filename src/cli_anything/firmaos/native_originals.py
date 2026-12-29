"""Download Portal files directly and office originals through their signed storage links."""

import hashlib
import re
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import UUID

import httpx

from .core.mcp import Failure

DOCUMENT = "/api/v1/office/documents/{document_id}/download"
EVIDENCE = "/api/v1/office/finance/client-funds/evidence/{document_id}/download"
PORTAL_DOWNLOADS = frozenset(
    {
        "/api/v1/hosted-client-portal/{slug}/documents/{document_id}/download",
        "/api/v1/hosted-client-portal/{slug}/document-submissions/{submission_id}/download",
        "/api/v1/office/clients/{client_id}/hosted-portal/document-submissions/{submission_id}/download",
    }
)
# Public storage origin in apps/frontend/fly.saas.toml. Never trust a host supplied by a link.
_HOST = "jbcndxfsmyrmadjvtkqt.supabase.co"
_PREFIX = "/storage/v1/object/sign/documents/"
_MAX = 50 * 1024 * 1024
_SIGNATURES = {
    "application/pdf": b"%PDF-",
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8\xff",
}


def _link(envelope, requested):
    if not isinstance(envelope, dict) or any(envelope.get(k, v) != v for k, v in requested.items()):
        raise ValueError
    url = envelope.get("download_url")
    if not isinstance(url, str) or not url.startswith("https://" + _HOST + _PREFIX):
        raise ValueError
    parts = urlsplit(url)
    key = unquote(parts.path.removeprefix(_PREFIX), errors="strict")
    fields = key.split("/")
    if (
        parts.netloc != _HOST
        or parts.fragment
        or not parse_qs(parts.query).get("token")
        or len(fields) < 3
        or fields[1] != "office"
        or any(segment in ("", ".", "..") for segment in fields)
        or any(c in key for c in "\\?#%")
        or any(ord(c) < 32 for c in url + key)
    ):
        raise ValueError
    UUID(fields[0])
    return url


def _receive(response, envelope, target, *, portal=False):
    media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    expected = envelope.get("mime_type")
    length = response.headers.get("content-length")
    if (
        response.status_code != 200
        or "content-range" in response.headers
        or (portal and length is None)
        or not media
        or media in {"text/html", "application/json", "application/problem+json"}
        or response.headers.get("content-encoding", "identity").lower() != "identity"
        or (
            expected
            and (
                not isinstance(expected, str) or expected.partition(";")[0].strip().lower() != media
            )
        )
        or (
            length is not None
            and (not re.fullmatch("[1-9][0-9]{0,7}", length) or int(length) > _MAX)
        )
    ):
        raise ValueError
    checksum = hashlib.sha256()
    signature = _SIGNATURES.get(media, b"")
    prefix_size = 256 if portal else len(signature)
    limit = int(length) if length else _MAX
    start = b""
    for block in response.iter_bytes():
        if target.tell() + len(block) > limit:
            raise ValueError
        start += block[: prefix_size - len(start)]
        checksum.update(block)
        target.write(block)
    size = target.tell()
    digest = checksum.hexdigest()
    if (
        not size
        or not start.startswith(signature)
        or (
            portal
            and re.match(
                rb"(?:\xef\xbb\xbf)?\s*<(?:!doctype\s+html|html|body|head)\b", start, re.IGNORECASE
            )
        )
        or (length and int(length) != size)
        or envelope.get("size_bytes", size) != size
        or envelope.get("sha256", digest) != digest
        or response.headers.get("X-Content-SHA256", digest).lower() != digest
    ):
        raise ValueError
    return {"sha256": digest, "mime_type": media}


def portal_download(response, target):
    """Portal responses declare an exact size but do not promise a source digest."""
    try:
        result = _receive(response, {"mime_type": "application/octet-stream"}, target, portal=True)
    except (ValueError, httpx.HTTPError):
        raise Failure("Arquivo do Portal inválido ou incompleto. Download descartado.", 4) from None
    return {**result, "sha256_origem": "calculado_localmente"}


def original(response, target, route, filters, *, evidence):
    requested = {"document_id": route["document_id"]}
    if evidence:
        requested.update({k: filters[k] for k in ("client_id", "process_id") if k in filters})
    try:
        if (
            response.status_code != 200
            or response.headers.get("content-type", "").partition(";")[0].strip().lower()
            != "application/json"
        ):
            raise ValueError
        response.read()
        envelope = response.json()
        url = _link(envelope, requested)
        # Isolate the transfer from session headers, office selection and cookies.
        with (
            httpx.Client(trust_env=False, follow_redirects=False, timeout=180) as storage,
            storage.stream("GET", url, headers={"Accept-Encoding": "identity"}) as body,
        ):
            receipt = _receive(body, envelope, target)
    except (ValueError, RecursionError, httpx.HTTPError, httpx.InvalidURL):
        hint = (
            "Confira o vínculo com o cliente e o processo na tela de recursos do cliente."
            if evidence
            else "Se autorizado, use firmaos ged baixar UUID --saida ARQUIVO_NOVO."
        )
        raise Failure("O link temporário ou o original não pôde ser validado. " + hint, 4) from None
    return {**requested, **receipt}
