"""Gerencie conexões e transfira arquivos privados do FirmaOS."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import stat
import sys
import secrets
import warnings
from contextlib import contextmanager
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID

_DEFAULT_ORIGIN = "https://api.firmaos.com.br"
_MAX_RESPONSE = 65_536
_FILE_LIMIT = 50 * 1024 * 1024
_BANK_FILE_LIMIT = 10 * 1024 * 1024
_LOGO_LIMIT = 10 * 1024 * 1024
_BLOCK_SIZE = 128 * 1024
_TOKEN_PREFIX = {"plataforma": "fmos_platform_", "portal": "fmos_pmt_"}
_CONNECTION_FIELDS = ("id", "label", "allow_write", "created_at", "expires_at", "revoked_at")
_DOWNLOADS = {"baixar-documento": "documents", "baixar-entrega": "submissions"}
_STAFF_DOWNLOAD = "baixar-envio-portal-escritorio"
_OFFICE_ORIGINAL = "baixar-original-escritorio"
_BANK_ORIGINAL = "baixar-extrato-original"
_BRANDING_LOGO = "enviar-logotipo"
_BRANDING = "/api/v1/office/branding"
_OFFICE_DOWNLOADS = {_STAFF_DOWNLOAD, _OFFICE_ORIGINAL, _BANK_ORIGINAL}
_FILE_TYPES = {
    ".pdf": ("application/pdf", b"%PDF-"),
    ".jpg": ("image/jpeg", b"\xff\xd8\xff"),
    ".jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    ".png": ("image/png", b"\x89PNG\r\n\x1a\n"),
}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def origin_of(address: str) -> str:
    parts = urlsplit(address)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or not parts.netloc.isascii()
        or any(ord(char) <= 32 or ord(char) == 127 for char in address)
    ):
        raise ValueError("Informe somente a origem HTTPS da API do FirmaOS")
    return f"https://{parts.netloc}"


def role_paths(role: str, office_slug: str | None) -> tuple[str, str]:
    if role == "plataforma" and office_slug is None:
        return "/api/v1/platform/mcp/connections", "/mcp/plataforma"
    if role == "portal" and office_slug and re.fullmatch(r"[a-z0-9-]{3,48}", office_slug):
        return f"/api/v1/hosted-client-portal/{office_slug}/mcp-connections", "/portal/mcp"
    raise ValueError("Informe o endereço do escritório somente para a conexão do Portal")


def _windows_descriptor(path: Path, *, create: bool, private: bool) -> int:
    """Open the final component itself and inspect permissions on the same handle."""
    import msvcrt

    try:
        import pywintypes
        import win32api
        import win32con
        import win32file
        import win32security as sec
    except ImportError as exc:
        raise OSError("No Windows instale o pacote completo do FirmaOS com pywin32.") from exc
    try:
        attributes = None
        if private:
            token = sec.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
            try:
                user = sec.GetTokenInformation(token, sec.TokenUser)[0]
            finally:
                token.Close()
            if create:
                # Restrict the ACL at creation time, before writing even one byte.
                sid = sec.ConvertSidToStringSid(user)
                attributes = pywintypes.SECURITY_ATTRIBUTES()
                attributes.bInheritHandle = False
                attributes.SECURITY_DESCRIPTOR = sec.ConvertStringSecurityDescriptorToSecurityDescriptor(
                    f"O:{sid}D:P(A;;FA;;;{sid})", 1
                )
        handle = win32file.CreateFile(
            str(path),
            win32con.GENERIC_WRITE | win32con.READ_CONTROL if create else win32con.GENERIC_READ,
            0 if create else win32con.FILE_SHARE_READ,
            attributes, win32con.CREATE_NEW if create else win32con.OPEN_EXISTING,
            getattr(win32con, "FILE_FLAG_OPEN_REPARSE_POINT", 0x00200000), None,
        )
        try:
            if win32file.GetFileType(handle) != 1:  # FILE_TYPE_DISK
                raise ValueError("Use um arquivo regular em disco.")
            info = win32file.GetFileInformationByHandle(handle)
            if info[0] & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY):
                raise PermissionError("Escolha um arquivo regular sem links.")
            if private:
                acl = sec.GetSecurityInfo(
                    handle, sec.SE_FILE_OBJECT,
                    sec.OWNER_SECURITY_INFORMATION | sec.DACL_SECURITY_INFORMATION,
                )
                dacl = acl.GetSecurityDescriptorDacl()
                if acl.GetSecurityDescriptorOwner() != user or dacl is None or info[7] != 1:
                    raise ValueError("Escolha um arquivo privado da própria conta.")
                trusted = {sec.ConvertSidToStringSid(user), "S-1-5-18", "S-1-5-32-544"}
                for index in range(dacl.GetAceCount()):
                    ace = dacl.GetAce(index)
                    if ace[0][0] == sec.ACCESS_DENIED_ACE_TYPE:
                        continue
                    if ace[0][0] != sec.ACCESS_ALLOWED_ACE_TYPE or sec.ConvertSidToStringSid(ace[-1]) not in trusted:
                        raise ValueError("Use um arquivo privado no perfil do usuário do Windows.")
            flags = os.O_BINARY | (os.O_WRONLY if create else os.O_RDONLY)
            fd = msvcrt.open_osfhandle(int(handle), flags)
            handle.Detach()  # The CRT descriptor now owns the handle.
            return fd
        except BaseException:
            handle.Close()
            if create:
                path.unlink(missing_ok=True)
            raise
    except pywintypes.error as exc:
        if exc.winerror in (80, 183):
            raise FileExistsError("Arquivo de saída já existe.") from None
        if exc.winerror in (2, 3):
            raise FileNotFoundError("Arquivo ausente.") from None
        raise OSError("Confira o arquivo e as permissões do Windows.") from exc


def open_input(path: Path, *, private: bool = False) -> int:
    """Return a read-only descriptor. Never follow a symlink at the destination."""
    if os.name == "nt":
        return _windows_descriptor(path, create=False, private=private)
    before = path.lstat()
    if stat.S_ISLNK(before.st_mode):
        raise OSError("Use um arquivo regular sem links.")
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Use um arquivo regular sem links.")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not os.path.samestat(before, info):
            raise ValueError("Arquivo substituído durante a abertura.")
        if private and (not hasattr(os, "geteuid") or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError("Use um arquivo regular privado da própria conta com permissão 0600")
        return fd
    except BaseException:
        os.close(fd)
        raise


def is_private_file(path: Path) -> bool:
    try:
        os.close(open_input(path, private=True))
    except (OSError, ValueError):
        return False
    return True


def _new_private_file(path: Path) -> int:
    if os.name == "nt":
        return _windows_descriptor(path, create=True, private=True)
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)


@contextmanager
def private_temporary(directory: Path):
    """Create a private sibling for atomic commits. Close before publishing on Windows."""
    path = directory / (".firmaos-" + secrets.token_hex(16))
    fd = _new_private_file(path)
    try:
        with os.fdopen(fd, "wb") as stream:
            yield path, stream
    finally:
        path.unlink(missing_ok=True)


def _read_private_file(path: Path, *, max_bytes: int = 16_384) -> str:
    with os.fdopen(open_input(path, private=True), "rb") as handle:
        value = handle.read(max_bytes + 1)
    if len(value) > max_bytes:
        raise ValueError("O arquivo da credencial excede o limite")
    try:
        return value.decode("ascii").strip()
    except UnicodeDecodeError:
        raise ValueError("O arquivo da credencial está inválido") from None


def private_input(label: str, limit: int, *, strip: bool = True) -> str:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            entered = getpass.getpass(f"{label} (entrada oculta): ")
    except (getpass.GetPassWarning, EOFError):
        raise ValueError("Use um terminal que permita ocultar a entrada") from None
    value = entered.strip() if strip else entered
    if not value or len(value) > limit:
        raise ValueError("O dado privado está vazio ou excede o limite")
    return value


@contextmanager
def private_output(path: Path):
    descriptor = _new_private_file(path)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def read_session(file: Path | None) -> str:
    token = (
        _read_private_file(file)
        if file is not None
        else private_input("Sessão pessoal do FirmaOS", 16_384)
    )
    if len(token) > 16_384 or not re.fullmatch(
        r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", token
    ):
        raise ValueError("Informe uma sessão válida da própria conta")
    return token


def request_api(
    origin: str,
    path: str,
    token: str | None,
    method: str,
    body: dict | None = None,
    *,
    office_id: UUID | None = None,
    response_limit: int = _MAX_RESPONSE,
) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if office_id is not None:
        headers["X-Office-Id"] = str(office_id)
    request = Request(
        origin + path,
        data=data,
        method=method,
        headers=headers,
    )
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=30) as response:
            raw = response.read(response_limit + 1)
    except HTTPError as exc:
        raise ValueError(
            f"A API recusou a operação (HTTP {exc.code}). Confira a sessão e as permissões da conta."
        ) from None
    except (URLError, TimeoutError):
        raise ValueError("Não foi possível confirmar a operação com a API") from None
    if len(raw) > response_limit:
        raise ValueError("Resposta acima do limite para esta operação")
    data = json.loads(raw) if raw else {}
    if not isinstance(data, dict):
        raise ValueError("Resposta de conexão inválida")
    return data


def public_connection(value) -> dict:
    if not isinstance(value, dict) or not isinstance(value.get("id"), str):
        raise ValueError("A API não confirmou o identificador da conexão")
    UUID(value["id"])
    return {key: value[key] for key in _CONNECTION_FIELDS if key in value}


def issue_connection(args, origin: str, path: str, endpoint: str, session: str) -> dict:
    # Reserve the destination before asking the API to issue a new secret.
    descriptor = _new_private_file(args.saida)
    public = None
    completed = False
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            result = request_api(
                origin, path, session, "POST", {"label": args.nome, "allow_write": args.escrita}
            )
            public = public_connection(result.get("connection", result))
            secret = result.get("token")
            if not isinstance(secret, str) or not re.fullmatch(
                re.escape(_TOKEN_PREFIX[args.perfil]) + r"[A-Za-z0-9_-]{24,256}", secret
            ):
                raise ValueError("A API não confirmou uma credencial do perfil solicitado")
            handle.write(secret + "\n")
        completed = True
        return {
            "endpoint": origin + endpoint,
            "arquivo_da_credencial": str(args.saida),
            "conexao": public,
        }
    finally:
        if not completed:
            if public is not None:
                try:
                    request_api(origin, path + "/" + str(UUID(public["id"])), session, "DELETE")
                except (OSError, ValueError):
                    print(
                        f"Confira a conexão emitida {public['id']} antes de tentar novamente.",
                        file=sys.stderr,
                    )
            args.saida.unlink(missing_ok=True)


def _portal_transfer(
    origin: str,
    path: str,
    token: str,
    method: str,
    data=None,
    mime_type=None,
    *,
    office_id: UUID | None = None,
    checked_headers: dict[str, str] | None = None,
):
    headers = {**(checked_headers or {}), "Authorization": f"Bearer {token}", "Accept-Encoding": "identity"}
    if office_id is not None:
        headers["X-Office-Id"] = str(office_id)
    if mime_type is not None:
        headers["Content-Type"] = mime_type
        headers["Accept"] = "application/json"
    else:
        headers["Accept"] = "application/octet-stream"
    client = build_opener(ProxyHandler({}), _NoRedirect())
    return client.open(
        Request(origin + path, data=data, headers=headers, method=method), timeout=90
    )


def _download_portal_file(
    origin: str,
    path: str,
    token: str,
    output: Path,
    expected: str | None,
    *,
    expected_size: int | None = None,
    office_id: UUID | None = None,
    verify_response_hash: bool = False,
) -> dict:
    if output.exists() or output.is_symlink():
        raise ValueError("O caminho de saída já existe")
    size = 0
    digest = hashlib.sha256()
    office_header = {"office_id": office_id} if office_id is not None else {}
    with _portal_transfer(origin, path, token, "GET", **office_header) as response:
        lengths = response.headers.get_all("Content-Length", [])
        if (
            response.status != 200
            or response.headers.get_content_type() != "application/octet-stream"
            or response.headers.get("Content-Encoding", "identity").lower() != "identity"
            or len(lengths) != 1
            or not re.fullmatch(r"[0-9]{1,8}", lengths[0])
            or not 0 < int(lengths[0]) <= _FILE_LIMIT
        ):
            raise ValueError("O Portal não retornou um arquivo com tamanho válido")
        declared = int(lengths[0])
        if expected_size is not None and declared != expected_size:
            raise ValueError("O tamanho informado pelo Portal diverge do tamanho conferido")
        if verify_response_hash:
            checksums = response.headers.get_all("X-Content-SHA256", [])
            if len(checksums) != 1 or not re.fullmatch(r"[a-f0-9]{64}", checksums[0]):
                raise ValueError("A API não confirmou o SHA-256 do original")
            if expected is not None and expected != checksums[0]:
                raise ValueError("O SHA-256 retornado diverge do original conferido")
            expected = checksums[0]
        with private_temporary(output.parent) as (tmp, file):
            while size < declared and (chunk := response.read(min(_BLOCK_SIZE, declared - size))):
                size += len(chunk)
                digest.update(chunk)
                file.write(chunk)
            if size != declared or response.read(1):
                raise ValueError("O arquivo recebido diverge do tamanho informado")
            checksum = digest.hexdigest()
            if expected and checksum != expected:
                raise ValueError("O SHA-256 do arquivo recebido diverge do esperado")
            file.flush()
            os.fsync(file.fileno())
            file.close()
            if os.name == "nt":
                os.rename(tmp, output)  # Windows rename never replaces an existing destination.
            else:
                os.link(tmp, output)
    return {"arquivo": str(output), "tamanho_bytes": size, "sha256": checksum}


def _portal_payload(
    source: Path, *, expected: str | None = None, expected_size: int | None = None
) -> tuple[bytes, str]:
    file_type = _FILE_TYPES.get(source.suffix.lower())
    if file_type is None:
        raise ValueError("Selecione um arquivo PDF, JPG ou PNG para a reserva")
    mime_type, signature = file_type
    descriptor = open_input(source)
    with os.fdopen(descriptor, "rb") as file:
        before = os.fstat(file.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= _FILE_LIMIT:
            raise ValueError("Selecione um arquivo regular entre 1 byte e 50 MiB")
        data = file.read(before.st_size + 1)
        after = os.fstat(file.fileno())
        if (
            len(data) != before.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
            or not data.startswith(signature)
        ):
            raise ValueError(
                "O arquivo mudou durante a leitura ou não corresponde ao tipo selecionado"
            )
    if expected_size is not None and len(data) != expected_size:
        raise ValueError("O tamanho do arquivo diverge da reserva")
    if expected is not None and hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("O SHA-256 do arquivo diverge da reserva")
    return data, mime_type


def _upload_portal_file(
    origin: str,
    path: str,
    token: str,
    source: Path,
    *,
    expected: str | None = None,
    expected_size: int | None = None,
) -> dict:
    data, mime_type = _portal_payload(source, expected=expected, expected_size=expected_size)
    with _portal_transfer(origin, path, token, "PUT", data, mime_type) as response:
        if (
            response.status not in {200, 201}
            or response.headers.get_content_type() != "application/json"
        ):
            raise ValueError("O Portal não confirmou o recibo do envio")
        receipt = response.read(_MAX_RESPONSE + 1)
    if len(receipt) > _MAX_RESPONSE:
        raise ValueError("O recibo do Portal excedeu o tamanho esperado")
    parsed = json.loads(receipt)
    if (
        not isinstance(parsed, dict)
        or not isinstance(parsed.get("id"), str)
        or parsed.get("status") not in {"pending_review", "accepted", "correction_requested"}
        or not isinstance(parsed.get("submitted_at"), str)
    ):
        raise ValueError("O Portal retornou um recibo de envio inválido")
    return {
        "id": str(UUID(parsed["id"])),
        "status": parsed["status"],
        "submitted_at": parsed["submitted_at"],
    }


def _download_office_file(args, origin: str) -> dict:
    if args.perfil != "escritorio" or args.escritorio is not None:
        raise ValueError("Use o perfil escritorio para baixar o original")
    if args.recurso is None or args.saida is None:
        raise ValueError("Informe --recurso e um novo caminho --saida")
    portal = args.acao == _STAFF_DOWNLOAD
    bank = args.acao == _BANK_ORIGINAL
    if portal:
        if args.cliente is None or not args.sha256 or args.tamanho_bytes is None:
            raise ValueError(
                "Informe --cliente, --sha256 e --tamanho-bytes conforme a resposta do MCP"
            )
        oauth_path = f"/mcp/files/staff-submissions/{args.cliente}/{args.recurso}"
        session_path = (
            f"/api/v1/office/clients/{args.cliente}/hosted-portal"
            f"/document-submissions/{args.recurso}/download"
        )
    elif bank:
        if not args.sha256 or not 0 < (args.tamanho_bytes or 0) <= _BANK_FILE_LIMIT:
            raise ValueError("Informe --sha256 e --tamanho-bytes conforme o plano do extrato")
        oauth_path = f"/mcp/files/bank-statements/{args.recurso}?expected_sha256={args.sha256}"
        session_path = (
            f"/api/v1/office/finance/hosted-reconciliation/imports/{args.recurso}/source"
        )
    else:
        oauth_path = f"/mcp/files/office-originals/{args.recurso}"
        session_path = f"/api/v1/office/documents/{args.recurso}/original-file"
    if args.sha256 is not None and not re.fullmatch(r"[a-f0-9]{64}", args.sha256):
        raise ValueError("Informe o SHA-256 conferido na resposta do MCP")
    if args.tamanho_bytes is not None and not 0 < args.tamanho_bytes <= _FILE_LIMIT:
        raise ValueError("Informe em --tamanho-bytes o tamanho conferido na resposta do MCP")
    if (
        args.arquivo_credencial is not None
        and args.arquivo_sessao is None
        and args.office_id is None
    ):
        token = _read_private_file(args.arquivo_credencial)
        if not re.fullmatch(r"fmos_oot_[A-Za-z0-9_-]{43}", token):
            raise ValueError("O arquivo precisa conter a credencial OAuth do perfil do escritório")
        path = oauth_path
    elif (
        args.arquivo_credencial is None
        and args.arquivo_sessao is not None
        and args.office_id is not None
    ):
        token = read_session(args.arquivo_sessao)
        path = session_path
    else:
        raise ValueError("Use --arquivo-credencial ou --arquivo-sessao com --office-id")
    return _download_portal_file(
        origin,
        path,
        token,
        args.saida,
        args.sha256,
        expected_size=args.tamanho_bytes,
        office_id=args.office_id,
        verify_response_hash=not portal,
    )


def _confirm_logo(preview: dict) -> None:
    if not sys.stdin.isatty():
        raise ValueError("Use um terminal interativo para conferir o arquivo e o escritório")
    print(json.dumps(preview, ensure_ascii=False, indent=2), file=sys.stderr)
    print("Digite TROCAR para confirmar o logotipo.", file=sys.stderr)
    try:
        answer = input().strip()
    except EOFError:
        answer = ""
    if answer != "TROCAR":
        raise ValueError("Troca de logotipo cancelada")


def _branding_payload(args) -> tuple[bytes, str, str]:
    """Validate the exact local bytes before either simulation or a signed upload."""
    file_type = _FILE_TYPES.get(args.origem_arquivo.suffix.lower())
    if file_type is None or file_type[0] not in {"image/png", "image/jpeg"}:
        raise ValueError("Selecione uma imagem PNG ou JPEG")
    mime, signature = file_type
    descriptor = open_input(args.origem_arquivo)
    with os.fdopen(descriptor, "rb") as file:
        size = os.fstat(file.fileno())
        if not stat.S_ISREG(size.st_mode) or not 0 < size.st_size <= _LOGO_LIMIT:
            raise ValueError("Selecione um arquivo regular de até 10 MiB")
        data = file.read(_LOGO_LIMIT + 1)
        after = os.fstat(file.fileno())
    if (
        len(data) != size.st_size or not data.startswith(signature)
        or after.st_mtime_ns != size.st_mtime_ns or after.st_ctime_ns != size.st_ctime_ns
    ):
        raise ValueError("O arquivo mudou durante a leitura ou não é uma imagem do tipo selecionado")
    checksum = hashlib.sha256(data).hexdigest()
    if (args.sha256 is not None and args.sha256 != checksum) or (
        args.tamanho_bytes is not None and args.tamanho_bytes != len(data)
    ):
        raise ValueError("O arquivo selecionado diverge do tamanho ou SHA-256 esperado")
    return data, mime, checksum


def _upload_branding_logo(args, origin: str) -> dict:
    if origin != _DEFAULT_ORIGIN:
        raise ValueError("Envie o logotipo somente pela API oficial do FirmaOS")
    if (
        args.perfil != "escritorio" or args.escritorio is not None or args.office_id is None
        or args.arquivo_credencial is not None or args.origem_arquivo is None
    ):
        raise ValueError("Use o perfil escritorio com --office-id, sessão do titular e --origem-arquivo")
    data, mime, checksum = _branding_payload(args)
    session = read_session(args.arquivo_sessao)
    current = request_api(origin, f"{_BRANDING}/identity", session, "GET", office_id=args.office_id)
    office, name, revision = str(args.office_id), current.get("display_name"), current.get("updated_at")
    if current.get("office_id") != office or not isinstance(name, str) or not name or not name.isprintable():
        raise ValueError("O FirmaOS não confirmou o escritório selecionado")
    if revision is None and "updated_at" in current:
        precondition = {"If-None-Match": "*"}
    elif isinstance(revision, str) and re.fullmatch(r"[0-9T:.+Z-]{20,40}", revision):
        precondition = {"If-Match": f'"{revision}"'}
    else:
        raise ValueError("O FirmaOS não confirmou a revisão da identidade")
    _confirm_logo({"escritório": name, "office_id": office, "arquivo": args.origem_arquivo.name, "sha256": checksum})
    with _portal_transfer(
        origin, f"{_BRANDING}/logo-file", session, "PUT", data, mime, office_id=args.office_id,
        checked_headers={**precondition, "X-Content-SHA256": checksum},
    ) as response:
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError("O FirmaOS não confirmou a troca do logotipo")
        body = response.read(_MAX_RESPONSE + 1)
    if len(body) > _MAX_RESPONSE:
        raise ValueError("A resposta da identidade excede o tamanho esperado")
    result = json.loads(body)
    if (
        not isinstance(result, dict) or result.get("office_id") != office or result.get("display_name") != name
        or not isinstance(result.get("updated_at"), str) or not isinstance(result.get("logo_size_bytes"), int)
        or not 0 < result["logo_size_bytes"] <= 96 * 1024
    ):
        raise ValueError("O FirmaOS não confirmou a identidade após a troca do logotipo")
    try:
        if datetime.fromisoformat(result["updated_at"]).utcoffset() is None:
            raise ValueError
    except ValueError:
        raise ValueError("O FirmaOS não confirmou a revisão após a troca do logotipo") from None
    return {field: result[field] for field in ("office_id", "display_name", "logo_size_bytes", "updated_at")}


def transfer_file(args, origin: str) -> dict:
    if args.acao == _BRANDING_LOGO:
        return _upload_branding_logo(args, origin)
    if args.acao in _OFFICE_DOWNLOADS:
        return _download_office_file(args, origin)
    if args.perfil != "portal" or args.escritorio or not args.arquivo_credencial:
        raise ValueError("Use o perfil portal e o arquivo privado da conexão MCP do cliente")
    download = _DOWNLOADS.get(args.acao)
    if download and (args.recurso is None or args.saida is None):
        raise ValueError("Informe --recurso e um novo caminho --saida para o download")
    if not download and (args.item is None or args.reserva is None or args.origem_arquivo is None):
        raise ValueError("Informe --item, --reserva e --origem-arquivo para o envio")
    if args.sha256 and not re.fullmatch(r"[a-f0-9]{64}", args.sha256):
        raise ValueError("Informe um SHA-256 válido do arquivo esperado")
    token = _read_private_file(args.arquivo_credencial)
    if not re.fullmatch(r"fmos_pmt_[A-Za-z0-9_-]{43}", token):
        raise ValueError("O arquivo não contém uma credencial válida do Portal")
    base = "/portal/mcp/files"
    if download:
        path = f"{base}/{download}/{args.recurso}"
        return _download_portal_file(
            origin, path, token, args.saida, args.sha256,
            expected_size=getattr(args, "tamanho_bytes", None),
        )
    path = f"{base}/uploads/{args.item}/{args.reserva}"
    return _upload_portal_file(
        origin, path, token, args.origem_arquivo,
        expected=args.sha256, expected_size=getattr(args, "tamanho_bytes", None),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    transfers = (*_DOWNLOADS, "enviar-arquivo", _BRANDING_LOGO, *sorted(_OFFICE_DOWNLOADS))
    parser.add_argument("acao", choices=("emitir", "listar", "revogar", *transfers))
    parser.add_argument("perfil", choices=(*_TOKEN_PREFIX, "escritorio"))
    parser.add_argument("--api", default=_DEFAULT_ORIGIN)
    parser.add_argument("--escritorio")
    parser.add_argument("--arquivo-sessao", type=Path)
    parser.add_argument("--arquivo-credencial", type=Path)
    parser.add_argument("--nome")
    parser.add_argument("--escrita", action="store_true")
    parser.add_argument("--saida", type=Path)
    parser.add_argument("--conexao", type=UUID)
    parser.add_argument("--office-id", type=UUID)
    parser.add_argument("--cliente", type=UUID)
    parser.add_argument("--recurso", type=UUID)
    parser.add_argument("--item", type=UUID)
    parser.add_argument("--reserva", type=UUID)
    parser.add_argument("--origem-arquivo", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--tamanho-bytes", type=int)
    args = parser.parse_args()
    try:
        origin = origin_of(args.api)
        if args.acao in transfers:
            print(json.dumps(transfer_file(args, origin), ensure_ascii=False, indent=2))
            return 0
        path, endpoint = role_paths(args.perfil, args.escritorio)
        if args.acao == "emitir" and (not args.nome or args.saida is None):
            raise ValueError("Informe --nome e --saida para emitir uma conexão")
        if args.acao == "revogar" and args.conexao is None:
            raise ValueError("Informe --conexao para revogar a conexão escolhida")
        session = read_session(args.arquivo_sessao)
        if args.acao == "emitir":
            result = issue_connection(args, origin, path, endpoint, session)
        elif args.acao == "revogar":
            request_api(origin, path + "/" + str(args.conexao), session, "DELETE")
            result = {"conexao_revogada": str(args.conexao)}
        else:
            response = request_api(origin, path, session, "GET")
            connections = response.get("connections")
            if not isinstance(connections, list):
                raise ValueError("Resposta de conexões inválida")
            result = {
                "endpoint": origin + endpoint,
                "conexoes": [public_connection(item) for item in connections],
            }
    except HTTPError as exc:
        print(f"O FirmaOS recusou a transferência (HTTP {exc.code}).", file=sys.stderr)
        return 1
    except (URLError, HTTPException):
        print(
            "O FirmaOS não confirmou a transferência. Confira o pedido antes de repetir.",
            file=sys.stderr,
        )
        return 1
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
