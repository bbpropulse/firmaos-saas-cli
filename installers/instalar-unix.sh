#!/bin/sh
# FirmaOS CLI · instalador por usuário para macOS e Linux.
# Este arquivo é autossuficiente e idêntico nos dois sistemas.
set -eu
umask 077

VERSION=1.5.0
WHEEL="firmaos_saas_cli-${VERSION}-py3-none-any.whl"
WHEEL_SHA=b35e5c6723d0159fd7b4837622056641500d5932aae2c0231343e74871e9a9ef
RELEASE="https://github.com/bbpropulse/firmaos-saas-cli/releases/download/v$VERSION"
UV_VERSION=0.14.0

fail() {
    printf 'Erro: %s\n' "$*" >&2
    exit 1
}

download() {
    curl -q -fsSL --proto '=https' --proto-redir '=https' --retry 3 \
        --connect-timeout 15 --max-time 300 --output "$2" "$1" ||
        fail "Não foi possível baixar $1. Confira sua conexão e tente novamente."
    if command -v sha256sum >/dev/null 2>&1; then
        digest=$(sha256sum < "$2")
    elif command -v shasum >/dev/null 2>&1; then
        digest=$(shasum -a 256 < "$2")
    else
        fail 'Instale sha256sum ou shasum para verificar os pacotes.'
    fi
    [ "${digest%% *}" = "$3" ] || fail "SHA-256 inválido em ${1##*/}. Instalação interrompida."
}

bootstrap_uv() {
    case "$(uname -m)" in
        arm64|aarch64) arch=aarch64 ;;
        x86_64|amd64) arch=x86_64 ;;
        *) fail 'Use um computador x64 ou ARM64.' ;;
    esac
    case "$(uname -s)" in
        Darwin) target="$arch-apple-darwin" ;;
        Linux)
            libc=gnu
            if [ -e "/lib/ld-musl-$arch.so.1" ]; then libc=musl; fi
            target="$arch-unknown-linux-$libc"
            ;;
        *) fail 'Este instalador funciona no macOS e no Linux.' ;;
    esac
    # SHA-256 dos arquivos oficiais da versão do uv indicada acima.
    case "$target" in
        aarch64-apple-darwin)       sha=9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1 ;;
        x86_64-apple-darwin)        sha=07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45 ;;
        aarch64-unknown-linux-gnu)  sha=8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef ;;
        x86_64-unknown-linux-gnu)   sha=5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9 ;;
        aarch64-unknown-linux-musl) sha=b2e6fd5c9810c7a510850c23d53b673c46c38cbdf88c20c20a4e2f2fcc6c699c ;;
        x86_64-unknown-linux-musl)  sha=faea6f7a44be208b108a0356a889cad02491e558920276c8622cf8c9d2caca08 ;;
        *) fail 'Plataforma sem instalador disponível.' ;;
    esac
    printf 'Baixando o uv %s para %s…\n' "$UV_VERSION" "$target"
    download "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$target.tar.gz" "$tmp/uv.tar.gz" "$sha"
    tar -xzf "$tmp/uv.tar.gz" -C "$tmp" "uv-$target/uv" || fail 'Não foi possível extrair o uv.'
    mkdir -p "$HOME/.local/bin"
    uv="$HOME/.local/bin/uv"
    [ ! -e "$uv" ] && [ ! -L "$uv" ] || fail "Já existe um arquivo em $uv. Confira suas permissões."
    install -m 700 "$tmp/uv-$target/uv" "$uv"
}

main() {
    case "${HOME:-}" in /*) ;; *) fail 'Confira a pasta pessoal do seu usuário.' ;; esac
    command -v curl >/dev/null 2>&1 || fail 'Instale o curl e tente novamente.'
    # Conserve o wheel no caminho registrado pelo uv para reinstalações.
    releases="$HOME/.local/share/firmaos-saas-cli/releases"
    mkdir -p "$releases"
    tmp=$(mktemp -d "$releases/.instalar.XXXXXXXX")
    trap 'rm -rf "$tmp"' EXIT
    trap 'exit 1' HUP INT TERM
    printf 'Baixando e verificando o FirmaOS CLI %s…\n' "$VERSION"
    download "$RELEASE/$WHEEL" "$tmp/$WHEEL" "$WHEEL_SHA"

    if command -v uv >/dev/null 2>&1; then
        uv=uv
    elif [ -x "$HOME/.local/bin/uv" ]; then
        uv="$HOME/.local/bin/uv"
    else
        bootstrap_uv
    fi
    wheel="$releases/$WHEEL"
    [ ! -L "$wheel" ] && [ ! -d "$wheel" ] || fail "Há um link ou diretório em $wheel."
    if ! cmp -s "$tmp/$WHEEL" "$wheel"; then
        mv -f "$tmp/$WHEEL" "$wheel"
    fi
    bin=$("$uv" --no-config tool dir --bin)
    printf 'Instalando o FirmaOS e as dependências com Python 3.13…\n'
    "$uv" --no-config tool install --quiet --managed-python --python 3.13 "$wheel" ||
        fail 'Confira a mensagem do uv acima e tente novamente.'
    version=$("$bin/firmaos" --version)
    [ "$version" = "firmaos-saas-cli, version $VERSION" ] || fail "Versão inesperada em $bin/firmaos."
    if [ "$(command -v firmaos || :)" != "$bin/firmaos" ]; then
        if [ -z "${SHELL:-}" ]; then
            case "$(uname -s)" in Darwin) SHELL=/bin/zsh ;; *) SHELL=/bin/bash ;; esac
            export SHELL
        fi
        # O uv também retorna erro se o arquivo do shell já foi atualizado.
        "$uv" --no-config tool update-shell >"$tmp/shell.log" 2>&1 ||
            printf 'Se o comando não aparecer, inclua %s no PATH do seu terminal.\n' "$bin"
    fi
    printf '\nFirmaOS CLI %s instalado em %s/firmaos.\n' "$VERSION" "$bin"
    printf 'Abra um novo terminal e execute firmaos login para entrar pelo navegador.\n'
}

main
