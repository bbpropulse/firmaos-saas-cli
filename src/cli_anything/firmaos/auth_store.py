"""Per-profile OAuth credentials, with one refresh writer across CLI processes."""

import json
import os
import stat
import sys
import tempfile
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from filelock import FileLock, Timeout


class AuthError(RuntimeError):
    """Safe to display in the terminal. Never include provider bodies or tokens."""


def _keyring():
    # Do not fall back to a plaintext backend supplied by an installed plugin.
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    elif sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring as Keyring
    else:
        from keyring.backends.SecretService import Keyring
    return Keyring()


def _private_directory(path: Path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or (
        os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077)
    ):
        raise AuthError("Use uma pasta privada para o CLI, com permissão 0700 no Unix.")


class SessionStore:
    """The local marker contains no credentials when a system vault is in use."""

    def __init__(self, profile: str, endpoint: str, storage: str | None):
        config = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
        home = Path(os.getenv("FIRMAOS_CLI_HOME") or config / "firmaos-saas-cli")
        if not home.is_absolute():
            raise AuthError("Informe o caminho absoluto da pasta FIRMAOS_CLI_HOME.")
        self.storage = storage or os.getenv("FIRMAOS_CLI_STORAGE") or "keyring"
        if self.storage not in ("keyring", "file") or (
            self.storage == "file" and os.name != "posix"
        ):
            raise AuthError("Escolha keyring ou, em sistemas Unix, file para o armazenamento.")
        # A custom configuration home may be used by a second process or a test.
        # Its vault entry and refresh lock must address the same isolated session.
        self.key = sha256(f"{home.resolve()}\n{endpoint}\n{profile}".encode()).hexdigest()
        self.path = home / "sessions" / (self.key + ".json")

    @contextmanager
    def locked(self):
        try:
            _private_directory(self.path.parent)
            with FileLock(self.path.with_suffix(".lock"), mode=0o600, timeout=20):
                yield
        except Timeout:
            raise AuthError("Perfil em uso por outro comando. Aguarde a conclusão.") from None
        except OSError:
            raise AuthError("Confira o acesso à pasta privada de sessões do CLI.") from None

    def _vault(self, action: str, *values):
        try:
            backend = _keyring()
            return getattr(backend, action)("firmaos-saas-cli", self.key, *values)
        except Exception:  # noqa: BLE001  Native vault exceptions can contain secrets.
            raise AuthError(
                "Não foi possível acessar o cofre do sistema. Desbloqueie o cofre. "
                "Em Unix, FIRMAOS_CLI_STORAGE=file permite optar por arquivo privado 0600."
            ) from None

    def check_available(self):
        """Check vault access before the user authorizes a connection against their quota."""
        self.read()
        if self.storage == "keyring":
            self._vault("get_password")

    def read(self, *, secrets: bool = False) -> dict | None:
        try:
            fd = os.open(
                self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            )
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > 32768
                or (os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077))
            ):
                raise AuthError("A sessão precisa de um arquivo particular com permissão 0600.")
            try:
                record = json.load(stream)
                if not isinstance(record, dict) or record.get("storage") != self.storage:
                    raise AuthError("Selecione o armazenamento original com FIRMAOS_CLI_STORAGE.")
                if secrets and self.storage == "keyring" and not record.get("refreshing"):
                    saved = self._vault("get_password")
                    if not saved:
                        raise AuthError("Sessão ausente no cofre. Faça login novamente.")
                    record["credentials"] = json.loads(saved)
                return record
            except (UnicodeError, ValueError):
                raise AuthError("Sessão local inválida. Faça login novamente.") from None

    def _replace(self, record: dict):
        fd, name = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(record, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
        finally:
            Path(name).unlink(missing_ok=True)

    def save(self, record: dict):
        if self.storage == "keyring":
            self._vault("set_password", json.dumps(record["credentials"]))
            record = {k: v for k, v in record.items() if k != "credentials"}
        self._replace(record)

    def mark_refresh(self, record: dict):
        # Replaying a consumed refresh token revokes the entire FirmaOS grant.
        # If the process exits mid-exchange, never retry the old token.
        public = {k: v for k, v in record.items() if k != "credentials"}
        self._replace(dict(public, refreshing=True))

    def clear(self):
        if self.read() is not None:
            if self.storage == "keyring" and self._vault("get_password") is not None:
                self._vault("delete_password")
            self.path.unlink()
