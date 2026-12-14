import re

import pytest
from starlette.testclient import TestClient

from footprint import db, profile, rank, sender, tracker
from footprint.scan import scan
from footprint.web.app import create_app

TOKEN = "test-token-123"


@pytest.fixture
def setup(tmp_path, mbox, proton_csv, monkeypatch):
    path = tmp_path / "w.db"
    c = db.connect(path)
    scan(c, [mbox], [proton_csv])
    rank.refresh_rankings(c)
    tracker.sync_from_services(c)
    c.close()
    app = create_app(path, TOKEN)
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    return app, client, path


def login(client):
    r = client.get(f"/?token={TOKEN}", follow_redirects=False)
    assert r.status_code == 303 and "footprint_session" in r.headers["set-cookie"]
    assert "samesite=strict" in r.headers["set-cookie"].lower()
    client.cookies.set("footprint_session", TOKEN)
    return client


def csrf(app):
    return app.state.fp.csrf


def test_requires_token_and_loopback_host(setup):
    app, client, _ = setup
    assert client.get("/next").status_code == 403
    assert client.get(f"/?token=wrong").status_code == 403
    evil = TestClient(app, base_url="http://evil.example:8765")
    evil.cookies.set("footprint_session", TOKEN)
    assert evil.get("/next").status_code == 403  # DNS rebinding


def test_pages_render(setup):
    app, client, _ = setup
    login(client)
    for url in ("/next", "/items", "/items?open=1&kind=account", "/services", "/services?all=1", "/drafts",
                "/settings", "/unlock", "/items/rows?q=spot"):
        r = client.get(url)
        assert r.status_code == 200, url
        assert "default-src 'self'" in r.headers["content-security-policy"]
    assert "Spotify" in client.get("/items").text
    item_id = re.search(r'href="/items/(\d+)">Spotify', client.get("/items").text).group(1)
    page = client.get(f"/items/{item_id}").text
    assert "Your Spotify Premium receipt" in page and "support.spotify.com" in page
    assert client.get("/items.csv").text.startswith("id,kind,title")


def test_post_requires_csrf_and_same_origin(setup):
    app, client, _ = setup
    login(client)
    assert client.post("/items/defaults").status_code == 403
    r = client.post("/items/defaults", data={"csrf": "nope"})
    assert r.status_code == 403
    r = client.post("/items/defaults", data={"csrf": csrf(app)}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/items/defaults", data={"csrf": csrf(app)}, headers={"origin": "null"})
    assert r.status_code == 403
    r = client.post("/items/defaults", data={"csrf": csrf(app)}, headers={"origin": "http://127.0.0.1:9999"})
    assert r.status_code == 403
    # what a real browser sends for a same-origin form post
    r = client.post("/items/defaults", data={"csrf": csrf(app)}, headers={"origin": "http://127.0.0.1:8765"},
                    follow_redirects=False)
    assert r.status_code == 303
    r = client.post("/items/defaults", data={"csrf": csrf(app)}, follow_redirects=False)
    assert r.status_code == 303
    r = client.post("/items/defaults", headers={"x-csrf-token": csrf(app)}, follow_redirects=False)
    assert r.status_code == 303


def test_csrf_in_form_body_reaches_endpoint(setup):
    """Browsers put the token in the form body; the endpoint must still see every field."""
    app, client, path = setup
    login(client)
    r = client.post("/items/new", data={"csrf": csrf(app), "kind": "manual", "title": "Shred old statements"},
                    headers={"origin": "http://127.0.0.1:8765"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/items/")
    assert "Shred old statements" in client.get(r.headers["location"]).text


def test_status_change_notes_and_delistd_upload(setup):
    app, client, path = setup
    login(client)
    h = {"x-csrf-token": csrf(app)}
    item_id = re.search(r'href="/items/(\d+)">Spotify', client.get("/items").text).group(1)
    r = client.post(f"/items/{item_id}/status", data={"status": "requested", "row": "1"}, headers=h)
    assert r.status_code == 200 and "<tr" in r.text and 'value="requested" selected' in r.text
    r = client.post(f"/items/{item_id}/notes", data={"notes": "called support"}, headers=h)
    assert "Saved" in r.text
    with open("tests/fixtures/delistd_export.json", "rb") as fh:
        r = client.post(f"/import-delistd?csrf={csrf(app)}", files={"file": ("d.json", fh, "application/json")},
                        follow_redirects=False)
    assert r.status_code == 303 and "9%20brokers" in r.headers["location"]
    c = db.connect(path)
    assert c.execute("SELECT notes FROM items WHERE id=?", (item_id,)).fetchone()[0] == "called support"
    assert c.execute("SELECT COUNT(*) FROM items WHERE kind='broker'").fetchone()[0] == 9


def test_draft_review_send_flow(setup, monkeypatch, tmp_path):
    app, client, path = setup
    login(client)
    h = {"x-csrf-token": csrf(app)}
    monkeypatch.setattr(profile, "SCRYPT_N", 2**12)
    p = profile.Profile(full_name="Alex Example", country="US", state="CO", smtp_from="alex@example.org",
                        smtp_username="u", smtp_password="p")
    monkeypatch.setattr(profile, "save", lambda *a, **k: None)
    blob = profile.encrypt(p, "passphrase-123", n=2**12)
    import json
    profile_path = tmp_path / "fphome" / "profile.enc"
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    profile_path.write_text(json.dumps(blob))

    item_id = re.search(r'href="/items/(\d+)">Spotify', client.get("/items").text).group(1)
    r = client.post("/drafts/new", data={"item_id": item_id}, headers=h, follow_redirects=False)
    assert r.headers["location"].startswith("/drafts?msg=Draft%20created.#d")
    draft_id = int(r.headers["location"].split("#d")[1])
    client.post(f"/drafts/{draft_id}/edit", data={"to_addr": "privacy@spotify.com", "account_email": "alex@example.org",
                                                 "username": "", "template": "auto"}, headers=h)

    # locked: preview redirects to unlock
    r = client.get(f"/drafts/{draft_id}/preview", follow_redirects=False)
    assert r.status_code == 303 and "/unlock" in r.headers["location"]
    r = client.post("/unlock", data={"passphrase": "wrong-passphrase", "next": "/drafts"}, headers=h, follow_redirects=False)
    assert "Wrong" in r.headers["location"] or "wrong" in r.headers["location"].lower()
    client.post("/unlock", data={"passphrase": "passphrase-123", "next": "/drafts"}, headers=h)
    r = client.get(f"/drafts/{draft_id}/preview")
    assert "Colorado Privacy Act" in r.text and "Alex Example" in r.text and "mailto:" in r.text

    r = client.post("/drafts/review", data={"ids": [str(draft_id)]}, headers=h)
    assert "Approve and send 1 email" in r.text

    sent = []

    class Fake:
        def login(self, u, p): pass
        def send_message(self, m): sent.append(m)
        def quit(self): pass

    monkeypatch.setattr(sender, "default_smtp", lambda *a: Fake())
    # without ticking approval: nothing is sent
    r = client.post("/drafts/send", data={"ids": [str(draft_id)]}, headers=h, follow_redirects=False)
    assert "Not%20sent" in r.headers["location"] and not sent
    r = client.post("/drafts/send", data={"ids": [str(draft_id)], "confirm": "yes"}, headers=h, follow_redirects=False)
    assert "Sent%201" in r.headers["location"]
    assert len(sent) == 1 and sent[0]["To"] == "privacy@spotify.com"
    c = db.connect(path)
    assert c.execute("SELECT status FROM drafts WHERE id=?", (draft_id,)).fetchone()[0] == "sent"
    assert c.execute("SELECT approved_by FROM batches").fetchone()[0] == "ui"
