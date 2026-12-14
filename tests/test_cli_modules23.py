import json

import pytest

from footprint import cli, profile, sender

FIX = "tests/fixtures/"


@pytest.fixture
def ready(tmp_path, isolated_home, monkeypatch):
    """A scanned database plus an encrypted profile unlocked via FOOTPRINT_PASSPHRASE."""
    dbp = str(tmp_path / "c.db")
    assert cli.main(["--db", dbp, "scan", FIX + "synthetic.mbox"]) == 0
    isolated_home.mkdir(parents=True, exist_ok=True)
    p = profile.Profile(full_name="Alex Example", country="US", state="TX", smtp_from="alex@example.org",
                        smtp_username="u", smtp_password="p")
    (isolated_home / "profile.enc").write_text(json.dumps(profile.encrypt(p, "pass-phrase-1", n=2**12)))
    monkeypatch.setenv("FOOTPRINT_PASSPHRASE", "pass-phrase-1")
    return dbp


def test_items_next_import(ready, capsys, tmp_path):
    assert cli.main(["--db", ready, "import-delistd", FIX + "delistd_export.json"]) == 0
    assert "9 brokers, 9 new" in capsys.readouterr().out
    assert cli.main(["--db", ready, "items", "--add-defaults", "--kind", "manual"]) == 0
    assert "Freeze credit at Equifax" in capsys.readouterr().out
    assert cli.main(["--db", ready, "next"]) == 0
    out = capsys.readouterr().out
    assert " 1. " in out and "10. " in out
    out_csv = tmp_path / "items.csv"
    assert cli.main(["--db", ready, "items", "--csv", str(out_csv)]) == 0
    assert len(out_csv.read_text().splitlines()) > 20
    assert cli.main(["--db", ready, "status", "1", "requested", "--note", "emailed"]) == 0
    assert "requested" in capsys.readouterr().out


def test_draft_and_send_needs_typed_approval(ready, capsys, tmp_path, monkeypatch):
    assert cli.main(["--db", ready, "draft"]) == 0  # lists eligible, drafts nothing
    assert "Tiny Recipe App" in capsys.readouterr().out
    eml_dir = tmp_path / "emls"
    assert cli.main(["--db", ready, "draft", "--domain", "spotify.com", "--to", "privacy@spotify.com",
                     "--eml-dir", str(eml_dir)]) == 0
    emls = list(eml_dir.glob("*.eml"))
    assert len(emls) == 1 and "Texas Data Privacy and Security Act" in emls[0].read_text()

    sent = []

    class Fake:
        def login(self, u, p): pass
        def send_message(self, m): sent.append(m)
        def quit(self): pass

    monkeypatch.setattr(sender, "default_smtp", lambda *a: Fake())
    assert cli.main(["--db", ready, "send", "--dry-run"]) == 0
    monkeypatch.setattr("builtins.input", lambda prompt: "yes")  # anything but SEND
    assert cli.main(["--db", ready, "send"]) == 1
    assert not sent
    monkeypatch.setattr("builtins.input", lambda prompt: "SEND")
    assert cli.main(["--db", ready, "send"]) == 0
    assert len(sent) == 1 and sent[0]["To"] == "privacy@spotify.com"


def test_ui_binds_loopback_only(monkeypatch):
    import uvicorn

    from footprint.web import app as webapp

    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    webapp.serve(port=8999, open_browser=False)
    assert seen["host"] == "127.0.0.1" and seen["port"] == 8999
