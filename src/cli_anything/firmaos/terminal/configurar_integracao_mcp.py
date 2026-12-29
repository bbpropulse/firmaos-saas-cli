"""Configure uma integração a partir do MCP em um terminal privado."""

import argparse
import base64
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

if __package__:
    from .hosted_mcp_access import (
        origin_of,
        private_input,
        private_output,
        read_session,
        request_api,
    )
else:
    from hosted_mcp_access import (
        origin_of,
        private_input,
        private_output,
        read_session,
        request_api,
    )

_APP = "https://app.firmaos.com.br"
_API = "https://api.firmaos.com.br"
_SETUP = "/api/v1/office/mcp/private-setup"
_PROVIDERS = {"openrouter", "asaas", "mcp_externo", "mcp_pessoal", "baileys", "zernio"}
_NETWORKS = ("zernio_whatsapp", "zernio_instagram")
_ZERNIO_ID = re.compile(r"[0-9a-fA-F]{24}")


def parse_setup_link(link: str, app: str) -> tuple[UUID, str]:
    path = urlsplit(link)
    if (
        f"{path.scheme}://{path.netloc}" != app
        or path.path != "/mcp/configurar"
        or path.query
        or len(link) > 4096
        or any(char.isspace() for char in link)
    ):
        raise ValueError("Informe o link privado de configuração emitido pelo FirmaOS.")
    fields = parse_qs(path.fragment, max_num_fields=2)
    if set(fields) != {"office", "request"} or any(len(values) != 1 for values in fields.values()):
        raise ValueError("O link de configuração está incompleto.")
    ticket = fields["request"][0]
    if len(ticket) > 2048 or not re.fullmatch(r"fmos_private_[A-Za-z0-9_-]+={0,2}", ticket):
        raise ValueError("O link de configuração está inválido.")
    return UUID(fields["office"][0]), ticket


def _select(records: list, field: str, identifier: str | None, description: str) -> dict:
    if identifier:
        for record in records:
            if record.get(field) == identifier:
                return record
    raise ValueError(f"Escolha {description} usando o identificador retornado pela consulta.")


def _revision(record: dict) -> int:
    version = record.get("version")
    if type(version) is not int or version < 0:
        raise ValueError("O servidor não confirmou a revisão da configuração.")
    return version


def _public_rows(records: list, *fields: str) -> list[dict]:
    return [{key: row[key] for key in fields if key in row} for row in records]


def _consult(provider: str, configuration: dict) -> dict:
    result = {"provedor": provider}
    if provider == "openrouter":
        result.update(
            version=_revision(configuration),
            key_configured=configuration.get("key_configured") is True,
        )
    elif provider == "asaas":
        result.update(
            account_id=configuration.get("account_id"),
            accounts=_public_rows(configuration["accounts"], "id", "name"),
        )
    elif provider == "mcp_externo":
        result.update(
            available_endpoints=configuration["available_endpoints"],
            connections=_public_rows(
                configuration["connections"], "id", "name", "endpoint", "status"
            ),
        )
    elif provider in {"baileys", "zernio"}:
        result["channels"] = _public_rows(
            configuration["channels"],
            "id",
            "name",
            "provider",
            "connection_state",
            "funnel_id",
            "stage_id",
        )
        if provider == "zernio":
            result["destinations"] = [
                {
                    "id": row["id"],
                    "name": row["name"],
                    "stages": _public_rows(row["stages"], "id", "name"),
                }
                for row in configuration["destinations"]
            ]
    return result


def _preview_openrouter(configuration: dict, command) -> dict:
    version = _revision(configuration)
    key = private_input("Chave OpenRouter", 1024)
    preview = command("preview", {"expected_version": version, "api_key": key})
    if (
        _revision(preview) != version
        or preview.get("connected") is not True
        or preview.get("inference_performed") is not False
    ):
        raise ValueError("O servidor não confirmou a prévia do OpenRouter para esta revisão.")
    models = _public_rows(
        preview["models"], "id", "name", "context_length", "input_price_per_token", "output_price_per_token"
    )
    if key in json.dumps(models, ensure_ascii=False):
        raise ValueError("Catálogo indisponível para esta chave OpenRouter.")
    return {"version": version, "connected": True, "inference_performed": False, "models": models}


def _zernio_payload(args, config: dict, command) -> dict:
    channel = _select(config["channels"], "id", args.canal, "o canal") if args.canal else None
    network = channel["provider"] if channel else args.rede
    if network not in _NETWORKS or (args.rede is not None and args.rede != network):
        raise ValueError("Informe a rede do Zernio compatível com o canal escolhido.")
    if args.acao == "salvar":
        funnel = _select(config["destinations"], "id", args.funil, "o funil")
        stage = _select(funnel["stages"], "id", args.etapa, "a etapa do funil")
        if not args.nome or not args.conta:
            raise ValueError("Informe --nome e a --conta do Zernio conferida.")
    if args.perfil_zernio is not None and (
        not _ZERNIO_ID.fullmatch(args.conta or "") or not _ZERNIO_ID.fullmatch(args.perfil_zernio)
    ):
        raise ValueError("Informe --conta e --perfil-zernio com os IDs de 24 caracteres.")
    key = private_input("Chave Zernio", 2048)
    if args.perfil_zernio is not None:
        account_id, profile_id = args.conta.lower(), args.perfil_zernio.lower()
    else:
        accounts = command("preview", {"api_key": key, "provider": network})["accounts"]
        if args.acao == "prever-contas":
            return {"accounts": _public_rows(accounts, "account_id", "label")}
        account = _select(accounts, "account_id", args.conta, "a conta do Zernio")
        account_id, profile_id = account["account_id"], account["profile_id"]
    return command(
        "save",
        {
            "api_key": key,
            "provider": network,
            "name": args.nome,
            "instance_name": account_id,
            "profile_id": profile_id,
            "funnel_id": funnel["id"],
            "stage_id": stage["id"],
            **(
                {"channel_id": channel["id"], "expected_version": _revision(channel)}
                if channel
                else {}
            ),
        },
    )


def _save(provider: str, args, config: dict, command) -> dict:
    if provider == "mcp_pessoal":
        if not args.nome or args.saida is None:
            raise ValueError(
                "Informe --nome e --saida para gravar a chave em um arquivo privado novo."
            )
        with private_output(args.saida) as file:
            response = command("save", {"label": args.nome})
            connection_id = UUID(response["connection"]["id"])
            token = response.get("token")
            if not isinstance(token, str) or not re.fullmatch(r"fmos_mcp_[A-Za-z0-9_-]{43}", token):
                raise ValueError(
                    "A chave retornada está inválida. Confira a lista de conexões antes de tentar novamente."
                )
            file.write(token.encode("ascii") + b"\n")
        return {
            "saved": True,
            "connection_id": str(connection_id),
            "arquivo_da_credencial": str(args.saida),
        }
    if provider == "openrouter":
        response = command(
            "save",
            {
                "expected_version": _revision(config),
                "api_key": private_input("Chave OpenRouter", 2048),
            },
        )
    elif provider == "asaas":
        account = _select(config["accounts"], "id", args.conta, "a conta financeira")
        response = command(
            "save",
            {
                "account_id": account["id"],
                "expected_revision": config["revision"],
                "api_key": private_input("Chave Asaas Sandbox", 2048),
            },
        )
    elif provider == "mcp_externo":
        if args.conexao:
            connection = _select(config["connections"], "id", args.conexao, "a conexão")
            if connection["endpoint"] not in config["available_endpoints"]:
                raise ValueError("O servidor desta conexão precisa estar aprovado pela plataforma.")
            payload = {
                "connection_id": connection["id"],
                "expected_version": _revision(connection),
                "name": args.nome or connection["name"],
            }
        else:
            if not args.nome or args.servidor not in config["available_endpoints"]:
                raise ValueError("Informe --nome e escolha um --servidor aprovado pela plataforma.")
            payload = {"name": args.nome, "endpoint": args.servidor, "purpose": args.finalidade}
        response = command(
            "save", {**payload, "token": private_input("Token do servidor MCP", 2048)}
        )
    elif provider == "zernio":
        response = _zernio_payload(args, config, command)
    else:
        raise ValueError("Use parear para conectar uma linha Baileys cadastrada.")
    if response.get("saved") is not True:
        raise ValueError(
            "O servidor ainda não confirmou a configuração. Consulte o estado antes de tentar novamente."
        )
    return {
        key: response[key]
        for key in ("saved", "version", "revision", "channel_id", "connection_id")
        if key in response
    }


def _pair(args, config: dict, command) -> dict:
    if args.saida is None or args.saida.exists() or args.saida.is_symlink():
        raise ValueError("Informe um novo caminho --saida para o PNG privado do QR.")
    phone = _select(config["channels"], "id", args.canal, "o telefone Baileys")
    state = phone["connection_state"]
    if state == "open":
        return {"connection_state": state}
    response = command(
        "pairing",
        {
            "channel_id": phone["id"],
            "expected_version": _revision(phone),
            "action": "pairing" if state == "connecting" else "connect",
        },
    )
    result = {"connection_state": response["connection_state"]}
    image = response.get("qr_image")
    if not image:
        return result
    if result["connection_state"] != "connecting" or not re.fullmatch(
        r"data:image/png;base64,[A-Za-z0-9+/]{1,89978}={0,2}",
        image,
    ):
        raise ValueError("O servidor não retornou um QR de pareamento válido.")
    try:
        expires = datetime.fromisoformat(response["display_until"])
    except (TypeError, ValueError):
        raise ValueError("O servidor não confirmou a validade do QR.") from None
    if expires.tzinfo is None or expires <= datetime.now(UTC):
        raise ValueError("O QR expirou. Consulte a linha e gere um novo código.")
    png = base64.b64decode(image.split(",", 1)[1], validate=True)
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("O QR de pareamento não é uma imagem PNG válida.")
    with private_output(args.saida) as file:
        file.write(png)
    return {**result, "arquivo_qr": str(args.saida), "disponivel_ate": expires.isoformat()}


def run(args) -> dict:
    api, app = origin_of(args.api), origin_of(args.app)
    office, ticket = parse_setup_link(private_input("Link privado do MCP", 4096), app)
    session = (
        read_session(args.arquivo_sessao) if args.arquivo_sessao
        else private_input(f"Sessão pessoal da API {api}", 16_384)
    )
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", session):
        raise ValueError("Informe a sessão pessoal autenticada do FirmaOS.")
    context = request_api(api, _SETUP, session, "POST", {"setup_ticket": ticket}, office_id=office)
    provider = context.get("provider")
    if provider not in _PROVIDERS or context.get("office_id") != str(office):
        raise ValueError("O servidor não confirmou a integração neste escritório.")
    if args.perfil_zernio is not None and (provider != "zernio" or args.acao != "salvar"):
        raise ValueError("Use --perfil-zernio apenas para salvar uma integração Zernio.")

    def command(action: str, payload: dict) -> dict:
        return request_api(
            api,
            f"{_SETUP}/providers/{action}",
            session,
            "POST",
            {"setup_ticket": ticket, "payload": payload},
            office_id=office,
            response_limit=1024 * 1024 if (provider, action) == ("openrouter", "preview") else 256 * 1024,
        )

    config = command("read", {})
    if args.acao == "consultar":
        return _consult(provider, config)
    if args.acao == "salvar":
        return _save(provider, args, config, command)
    if args.acao == "parear" and provider == "baileys":
        return _pair(args, config, command)
    if args.acao == "prever-contas" and provider == "zernio":
        return _zernio_payload(args, config, command)
    if args.acao == "prever-modelos" and provider == "openrouter":
        return _preview_openrouter(config, command)
    raise ValueError("A ação escolhida está indisponível para esta integração.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("acao", choices=("consultar", "salvar", "prever-modelos", "prever-contas", "parear"))
    parser.add_argument("--app", default=_APP, help="origem HTTPS confiável da aplicação")
    parser.add_argument("--arquivo-sessao", type=Path, help="arquivo local privado da sessão pessoal")
    parser.add_argument("--api", default=_API, help="origem HTTPS confiável da API")
    parser.add_argument("--conta", help="identificador da conta financeira ou da conta Zernio")
    parser.add_argument(
        "--perfil-zernio", help="ID do perfil Zernio para informar a conta manualmente"
    )
    parser.add_argument("--nome")
    parser.add_argument("--conexao", help="identificador da conexão MCP externa a atualizar")
    parser.add_argument("--servidor", help="endereço de um servidor MCP externo aprovado")
    parser.add_argument("--finalidade")
    parser.add_argument("--canal", help="identificador do telefone Baileys ou do canal Zernio")
    parser.add_argument("--rede", choices=_NETWORKS)
    parser.add_argument("--funil")
    parser.add_argument("--etapa")
    parser.add_argument("--saida", type=Path, help="novo arquivo privado para a chave ou o QR")
    args = parser.parse_args()
    try:
        result = run(args)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, TypeError, KeyError, AttributeError):
        print("Não foi possível confirmar a resposta ou gravar o arquivo privado.", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
