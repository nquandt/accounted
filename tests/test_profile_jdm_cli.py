import importlib.util
import json
from pathlib import Path

import pytest

from footprint import cli, jdm, profile

FIXTURES = Path(__file__).parent / "fixtures"


# ------------------------------------------------------------------ profile


def test_profile_roundtrip_and_no_plaintext(tmp_path, monkeypatch):
    monkeypatch.setattr(profile, "SCRYPT_N", 2**12)  # fast for tests
    p = profile.Profile(full_name="Alex Example", emails=["alex@example.org"],
                        postal_addresses=["1 Example Street"], date_of_birth="1990-01-01", state="CA")
    path = tmp_path / "profile.enc"
    blob = profile.encrypt(p, "correct horse battery", n=2**12)
    path.write_text(json.dumps(blob))
    text = path.read_text()
    for plain in ("Alex Example", "example.org", "Example Street", "1990-01-01"):
        assert plain not in text
    assert profile.load("correct horse battery", path) == p
    with pytest.raises(profile.ProfileError):
        profile.load("wrong passphrase!!", path)


def test_profile_rejects_empty_passphrase():
    with pytest.raises(profile.ProfileError):
        profile.encrypt(profile.Profile(), "", n=2**12)


# ---------------------------------------------------------------------- jdm


def test_vendored_jdm_loads_and_indexes():
    idx = jdm.default_index()
    assert len(idx) > 2000
    assert idx.lookup("spotify.com").name == "Spotify"
    assert idx.lookup("twitter.com").name == "X"
    assert idx.lookup("definitely-not-a-service.example") is None


def test_jdm_override_file_wins(isolated_home):
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "jdm_sites.json").write_text(
        json.dumps([{"name": "Only One", "url": "https://one.example.net/delete", "difficulty": "easy",
                     "domains": ["one.example.net"]}])
    )
    entries = jdm.load_entries()
    assert [e.name for e in entries] == ["Only One"]


def test_jdm_refresh_refuses_tiny_file(monkeypatch):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'[{"name": "x", "url": "https://x.example.net", "difficulty": "easy", "domains": []}]'

    monkeypatch.setattr(jdm.urllib.request, "urlopen", lambda *a, **k: Resp())
    with pytest.raises(ValueError):
        jdm.refresh()


# ---------------------------------------------------------------------- cli


def test_cli_scan_results_show(tmp_path, capsys):
    dbp = str(tmp_path / "cli.db")
    mbox = str(FIXTURES / "synthetic.mbox")
    pp = str(FIXTURES / "proton_pass_export.csv")
    assert cli.main(["--db", dbp, "scan", mbox, "--passwords", pp]) == 0
    out = capsys.readouterr().out
    assert "Spotify" in out and "payment" in out

    csv_path = tmp_path / "out.csv"
    assert cli.main(["--db", dbp, "results", "--csv", str(csv_path)]) == 0
    header = csv_path.read_text().splitlines()[0]
    assert header.startswith("rank,priority,reason,name,domain")

    assert cli.main(["--db", dbp, "show", "evernote"]) == 0
    out = capsys.readouterr().out
    assert "Your Evernote account has been closed" in out


def test_cli_hibp_requires_key(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli.main(["--db", str(tmp_path / "x.db"), "hibp", "--me", "a@example.org"])


# ------------------------------------------------------------------ fixture


def test_fixture_is_reproducible(tmp_path):
    spec = importlib.util.spec_from_file_location("make_fixture", FIXTURES / "make_fixture.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.main(tmp_path)
    for name in ("synthetic.mbox", "proton_pass_export.csv", "chrome_passwords.csv", "delistd_export.json"):
        assert (tmp_path / name).read_bytes() == (FIXTURES / name).read_bytes(), name
