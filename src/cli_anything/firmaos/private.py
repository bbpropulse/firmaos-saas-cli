"""First-party private setup and authenticated transfers using the terminal helpers."""

from __future__ import annotations

import re
import sys
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError

import click

from .core.mcp import Failure
from .native_session import read_session
from .terminal import configurar_integracao_mcp as setup
from .terminal import hosted_mcp_access as access

_FILE = click.Path(path_type=Path, dir_okay=False)
_SETUP_ACTIONS = ("consultar", "salvar", "prever-modelos", "prever-contas", "parear")
_UPLOAD = "enviar-arquivo"
_TRANSFERS = (*access._DOWNLOADS, _UPLOAD, access._BRANDING_LOGO, *sorted(access._OFFICE_DOWNLOADS))


def _private_call(fn, *args):
    """Never echo an exception containing the private link, credentials or the QR."""
    try:
        return fn(*args)
    except HTTPError as exc:
        raise Failure(f"O FirmaOS recusou a transferência (HTTP {exc.code}).", 4) from None
    except (OSError, HTTPException) as exc:
        raise Failure(
            "Falha na comunicação ou no arquivo privado. Confira o estado antes de repetir.", 5
        ) from exc
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise Failure(
            "O FirmaOS não confirmou a operação. Confira o link ou a credencial, a sessão, as permissões e os identificadores.",
            4,
        ) from exc


def _output_path(path):
    if path and (path.exists() or path.is_symlink()):
        raise click.UsageError("Escolha um caminho novo em --saida.")


@click.command("integracao")
@click.argument("acao", type=click.Choice(_SETUP_ACTIONS))
@click.option(
    "--sessao",
    "--arquivo-sessao",
    "arquivo_sessao",
    type=_FILE,
    help="Sessão pessoal do FirmaOS em arquivo 0600.",
)
@click.option("--conta", help="Conta financeira ou conta Zernio da consulta.")
@click.option("--perfil-zernio", help="ID do perfil Zernio para a escolha manual.")
@click.option("--nome")
@click.option("--conexao", help="Conexão MCP externa para atualizar.")
@click.option("--servidor", help="Endereço MCP permitido pela plataforma.")
@click.option("--finalidade")
@click.option("--canal", help="Telefone Baileys ou canal Zernio.")
@click.option("--rede", type=click.Choice(setup._NETWORKS))
@click.option("--funil")
@click.option("--etapa")
@click.option("--saida", type=_FILE, help="Arquivo privado novo para a chave pessoal ou o QR.")
@click.option("--confirmar", is_flag=True, help="Autorize salvar ou parear.")
@click.pass_obj
def integration(obj, acao, confirmar, **options):
    """Configure uma integração com o link privado emitido pelo MCP.

    Cole o link e as chaves só na entrada oculta do terminal. Se omitir
    --sessao, a sessão pessoal também será solicitada de forma oculta.
    """
    if obj.get("credential"):
        raise click.UsageError("A integração exige a sessão pessoal. Remova --credencial-mcp.")
    write = acao in ("salvar", "parear")
    if write and not (confirmar or obj["dry_run"]):
        raise click.UsageError("Use --confirmar para salvar ou parear a integração.")
    if acao == "parear" and (not options["canal"] or options["saida"] is None):
        raise click.UsageError("Informe --canal e --saida para parear.")
    _output_path(options["saida"])
    if obj["dry_run"]:
        return obj["emit"](
            {
                "simulacao": True,
                "acao": acao,
                "escrita": write,
                "confirmar": confirmar,
                "exige_confirmacao": write,
            }
        )
    if options["arquivo_sessao"]:
        read_session(options["arquivo_sessao"])
    if not sys.stdin.isatty():
        raise click.UsageError("Execute a configuração em terminal interativo com entrada oculta.")
    args = SimpleNamespace(acao=acao, app=setup._APP, api=setup._API, **options)
    obj["emit"](_private_call(setup.run, args))


def _office_oauth(auth, args):
    """Keep the profile token in memory when downloading without a credential file."""
    if auth.endpoint != access._DEFAULT_ORIGIN + "/mcp":
        raise click.UsageError("Esta transferência exige o MCP oficial do escritório.")
    if args.acao == access._STAFF_DOWNLOAD:
        path = f"/mcp/files/staff-submissions/{args.cliente}/{args.recurso}"
    elif args.acao == access._BANK_ORIGINAL:
        path = f"/mcp/files/bank-statements/{args.recurso}?expected_sha256={args.sha256}"
    else:
        path = f"/mcp/files/office-originals/{args.recurso}"
        if args.sha256:
            path += f"?expected_sha256={args.sha256}"
    token = auth.token()
    if not re.fullmatch(r"fmos_oot_[A-Za-z0-9_-]{43}", token):
        raise click.UsageError("Use login --modo perfil e selecione o escritório correspondente.")
    return access._download_portal_file(
        access._DEFAULT_ORIGIN,
        path,
        token,
        args.saida,
        args.sha256,
        expected_size=args.tamanho_bytes,
        verify_response_hash=args.acao != access._STAFF_DOWNLOAD,
    )


def _validate_logo(data: bytes, mime: str) -> None:
    from PIL import Image

    formats = ["PNG" if mime == "image/png" else "JPEG"]
    try:
        with Image.open(BytesIO(data), formats=formats) as image:
            if image.width * image.height > 25_000_000 or getattr(image, "n_frames", 1) != 1:
                raise ValueError
            image.verify()
        with Image.open(BytesIO(data), formats=formats) as image:
            image.load()
    except (Image.DecompressionBombError, OSError, SyntaxError, ValueError, OverflowError):
        raise click.UsageError(
            "Use uma imagem PNG ou JPEG íntegra, com um quadro e até 25 megapixels."
        ) from None


def _validate(args):
    if args.sha256 is not None and not re.fullmatch(r"[a-f0-9]{64}", args.sha256):
        raise click.UsageError("Use o SHA-256 hexadecimal do arquivo conferido.")
    if args.acao in (_UPLOAD, access._BRANDING_LOGO):
        if not args.origem_arquivo:
            raise click.UsageError("Informe o arquivo de envio em --origem-arquivo.")
    elif not args.recurso or not args.saida:
        raise click.UsageError("O download exige --recurso e --saida.")
    _output_path(args.saida)
    if args.perfil == "portal":
        if not args.arquivo_credencial or args.arquivo_sessao or args.office_id:
            raise click.UsageError("Use a credencial do Portal em --arquivo-credencial.")
        if args.acao == _UPLOAD and not (args.item and args.reserva):
            raise click.UsageError("Informe --item e --reserva para enviar ao Portal.")
        return
    if args.acao == access._BRANDING_LOGO:
        if not args.office_id or not args.arquivo_sessao or args.arquivo_credencial:
            raise click.UsageError("Use a sessão do titular e --office-id para enviar o logotipo.")
        return
    if bool(args.arquivo_sessao) != bool(args.office_id) or (
        args.arquivo_sessao and args.arquivo_credencial
    ):
        raise click.UsageError("Escolha OAuth, --arquivo-credencial ou --sessao com --office-id.")
    if args.acao == access._STAFF_DOWNLOAD and not args.cliente:
        raise click.UsageError("Informe --cliente conforme o plano do envio.")
    if args.acao in (access._STAFF_DOWNLOAD, access._BANK_ORIGINAL) and not (
        args.sha256 and args.tamanho_bytes
    ):
        raise click.UsageError("Use --sha256 e --tamanho-bytes conforme o plano do MCP.")
    if args.acao == access._BANK_ORIGINAL and args.tamanho_bytes > access._BANK_FILE_LIMIT:
        raise click.UsageError("O tamanho máximo do extrato é 10 MiB.")


@click.command("transferir")
@click.argument("acao", type=click.Choice(_TRANSFERS))
@click.option(
    "--sessao",
    "--arquivo-sessao",
    "arquivo_sessao",
    type=_FILE,
    help="Sessão pessoal 0600 do escritório.",
)
@click.option(
    "--arquivo-credencial", type=_FILE, help="Arquivo privado do Portal ou do perfil OAuth."
)
@click.option("--office-id", type=click.UUID, help="Escritório da sessão pessoal.")
@click.option("--cliente", type=click.UUID)
@click.option("--recurso", type=click.UUID)
@click.option("--item", type=click.UUID)
@click.option("--reserva", type=click.UUID)
@click.option("--origem-arquivo", type=_FILE)
@click.option("--saida", type=_FILE)
@click.option("--sha256")
@click.option("--tamanho-bytes", type=click.IntRange(1, access._FILE_LIMIT))
@click.option(
    "--confirmar", is_flag=True, help="Autorize o envio ao Portal ou a troca de logotipo."
)
@click.pass_obj
def transfer(obj, acao, confirmar, **options):
    """Baixe originais e documentos do Portal ou envie arquivos privados.

    O perfil é determinado pela ação. Downloads do escritório usam o OAuth
    ativo por padrão. Use os IDs, tamanhos e resumos do plano emitido pelo MCP.
    """
    if obj.get("credential"):
        if options["arquivo_credencial"]:
            raise click.UsageError("Informe uma única credencial para a transferência.")
        options["arquivo_credencial"] = obj["credential"]
    profile = "portal" if acao in access._DOWNLOADS or acao == _UPLOAD else "escritorio"
    args = SimpleNamespace(acao=acao, perfil=profile, escritorio=None, **options)
    write = acao in (_UPLOAD, access._BRANDING_LOGO)
    if write and not (confirmar or obj["dry_run"]):
        raise click.UsageError("Use --confirmar para autorizar o envio.")
    _validate(args)
    if acao == access._BRANDING_LOGO:
        try:
            # Pin the preflight bytes before opening the personal session. The
            # standalone uploader checks the same digest when it reopens the file.
            content, mime, args.sha256 = access._branding_payload(args)
            _validate_logo(content, mime)
            args.tamanho_bytes = len(content)
            del content
        except (ValueError, OSError):
            raise click.UsageError(
                "Confira a imagem PNG ou JPEG de até 10 MiB, o tamanho e o SHA-256."
            ) from None
    if obj["dry_run"]:
        if acao == _UPLOAD:
            try:
                access._portal_payload(
                    args.origem_arquivo, expected=args.sha256, expected_size=args.tamanho_bytes
                )
            except (ValueError, OSError):
                raise click.UsageError(
                    "Confira o arquivo, o tamanho e o SHA-256 da reserva."
                ) from None
        return obj["emit"](
            {
                "simulacao": True,
                "acao": acao,
                "perfil": profile,
                "escrita": write,
                "confirmar": confirmar,
                "exige_confirmacao": write,
            }
        )
    if args.arquivo_sessao:
        read_session(args.arquivo_sessao)
    if acao in access._OFFICE_DOWNLOADS and not (args.arquivo_sessao or args.arquivo_credencial):
        result = _private_call(_office_oauth, obj["oauth"](), args)
    else:
        result = _private_call(access.transfer_file, args, access._DEFAULT_ORIGIN)
    obj["emit"](result)


@click.command("destino-teste")
@click.argument("acao", type=click.Choice(["autorizar", "revogar"]))
@click.option("--sessao", required=True, type=_FILE)
@click.option("--escritorio", required=True, type=click.UUID)
@click.option("--canal", required=True, type=click.UUID)
@click.option("--versao", required=True, type=click.IntRange(1, 2_147_483_647))
@click.option("--destino", type=click.UUID, help="Identificador para revogar.")
@click.option("--confirmar", is_flag=True)
@click.pass_obj
def private_target(obj, acao, sessao, escritorio, canal, versao, destino, confirmar):
    """Autorize ou revogue o destinatário privado de teste de um canal do CRM.

    Solicita o telefone e o consentimento no terminal. Nenhuma mensagem é enviada.
    """
    if obj.get("credential"):
        raise click.UsageError("Use apenas a sessão pessoal do aplicativo.")
    revoke = acao == "revogar"
    if revoke != bool(destino):
        raise click.UsageError("Use --destino UUID somente para revogar.")
    if obj["dry_run"]:
        return obj["emit"](
            {
                "simulacao": True,
                "acao": acao,
                "canal": str(canal),
                "confirmar": confirmar,
                "exige_confirmacao": True,
            }
        )
    if not confirmar:
        raise click.UsageError("Confira o canal e a versão e use --confirmar.")
    if not revoke and not sys.stdin.isatty():
        raise click.UsageError("Autorize o telefone apenas em um terminal interativo.")
    session = read_session(sessao)
    body = {"channel_id": str(canal), "version": versao}
    if revoke:
        body.update(target_id=str(destino), revoke=True)
    else:
        number = _private_call(access.private_input, "Telefone com + e código do país", 16)
        if not re.fullmatch(r"\+[1-9][0-9]{7,14}", number):
            raise click.UsageError("Informe um telefone internacional válido.")
        if not click.confirm(
            "A pessoa concordou em receber os testes neste número?", default=False, err=True
        ):
            raise click.Abort()
        body.update(to=number, consent=True)

    def submit():
        return access.request_api(
            access._DEFAULT_ORIGIN,
            "/api/v1/office/crm/journey-providers/private-target",
            session,
            "POST",
            body,
            office_id=escritorio,
        )

    result = _private_call(submit)
    keys = ("revoked",) if revoke else ("target_id", "expires_at")
    if not isinstance(result, dict) or any(k not in result for k in keys):
        raise Failure("Confira o estado do destino no CRM antes de repetir.", 5)
    obj["emit"]({k: result[k] for k in keys})


def register(group: click.Group):
    group.add_command(integration)
    group.add_command(transfer)
    group.add_command(private_target)
