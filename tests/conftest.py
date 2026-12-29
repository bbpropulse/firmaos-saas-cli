"""Keep credentials and temporary receipts isolated from the user's CLI home."""

import pytest


@pytest.fixture(autouse=True)
def cli_home(tmp_path, monkeypatch):
    monkeypatch.setenv("FIRMAOS_CLI_HOME", str(tmp_path / "cli-home"))
