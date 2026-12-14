import socket
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail any test that tries to open a network connection."""

    def guard(*args, **kwargs):
        raise AssertionError("network access attempted during tests")

    monkeypatch.setattr(socket.socket, "connect", guard)
    monkeypatch.setattr(socket, "create_connection", guard)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "fphome"
    monkeypatch.setenv("FOOTPRINT_HOME", str(home))
    monkeypatch.delenv("FOOTPRINT_PASSPHRASE", raising=False)
    monkeypatch.delenv("HIBP_API_KEY", raising=False)
    return home


@pytest.fixture
def mbox():
    return FIXTURES / "synthetic.mbox"


@pytest.fixture
def proton_csv():
    return FIXTURES / "proton_pass_export.csv"


@pytest.fixture
def chrome_csv():
    return FIXTURES / "chrome_passwords.csv"
