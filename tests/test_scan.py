import json
import sqlite3
from datetime import datetime, timezone

import pytest

from footprint import db, hibp, rank
from footprint.db import loads
from footprint.scan import scan

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)
ME = ["alex.example@example.com", "alex@example.org"]


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def tiers(conn):
    return {r["domain"]: rank.TIER_LABELS[r["priority_tier"]] for r in rank.ranked(conn)}


def test_end_to_end_ranking(conn, mbox, proton_csv, chrome_csv):
    res = scan(conn, [mbox], [proton_csv, chrome_csv])
    rank.refresh_rankings(conn, now=NOW)

    assert res.messages_read == 39
    assert res.duplicates == 1
    assert res.inferred_addresses and res.my_addresses == ME

    t = tiers(conn)
    assert t["spotify.com"] == "payment"
    assert t["adobe.com"] == "payment"
    assert t["etsy.com"] == "payment"
    assert t["canva.com"] == "payment"
    assert t["dropbox.com"] == "dormant"
    assert t["myspace.com"] == "dormant"
    assert t["reddit.com"] == "dormant"          # via redditmail.com
    assert t["notion.so"] == "dormant"           # via makenotion.com
    assert t["linkedin.com"] == "other"
    assert t["evernote.com"] == "closed?"
    assert t["github.com"] == "other"            # password manager only
    assert t["example-oldboard.net"] == "other"  # browser CSV only

    # Personal mail, your own sent mail and freemail senders are not services.
    for domain in ("gmail.com", "acmecorp-example.com", "example.com", "example.org"):
        assert domain not in t

    # Order: payment before dormant before other before closed?
    order = [rank.TIER_LABELS[r["priority_tier"]] for r in rank.ranked(conn)]
    assert order == sorted(order, key=lambda x: list(rank.TIER_LABELS.values()).index(x))


def test_service_details(conn, mbox, proton_csv):
    scan(conn, [mbox], [proton_csv])
    rank.refresh_rankings(conn, now=NOW)
    sp = conn.execute("SELECT * FROM services WHERE domain='spotify.com'").fetchone()
    assert sp["name"] == "Spotify"
    assert sp["first_seen"].startswith("2016-02-01")
    assert sp["last_seen"].startswith("2026-06-01")
    assert sp["message_count"] == 12
    assert set(loads(sp["addresses"], [])) == set(ME)
    assert sp["jdm_url"].startswith("https://")
    assert sp["jdm_difficulty"] == "medium"

    dbx = conn.execute("SELECT * FROM services WHERE domain='dropbox.com'").fetchone()
    assert dbx["in_password_manager"] == 1
    assert "mail" in loads(dbx["sources"], []) and "password_manager" in loads(dbx["sources"], [])

    ms = conn.execute("SELECT category_counts FROM services WHERE domain='myspace.com'").fetchone()
    assert loads(ms[0], {}).get("signup") == 1

    unknown = conn.execute("SELECT * FROM services WHERE domain='tinyrecipe-example-app.com'").fetchone()
    assert unknown["name"] == "Tiny Recipe App" and unknown["jdm_url"] is None

    # newsletter-only hidden by default filter
    assert "medium.com" not in {r["domain"] for r in rank.ranked(conn, include_newsletters=False)}


def test_rescan_is_idempotent(conn, mbox, proton_csv):
    scan(conn, [mbox], [proton_csv])
    before = conn.execute("SELECT domain, message_count, category_counts FROM services ORDER BY domain").fetchall()
    ev_before = conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]
    res = scan(conn, [mbox], [proton_csv])
    assert res.messages_new == 0 and res.duplicates == 39
    after = conn.execute("SELECT domain, message_count, category_counts FROM services ORDER BY domain").fetchall()
    assert [tuple(r) for r in before] == [tuple(r) for r in after]
    assert conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] == ev_before


def test_explicit_addresses_skip_inference(conn, mbox):
    res = scan(conn, [mbox], [], my_addresses=["ALEX@example.org"])
    assert not res.inferred_addresses
    sp = conn.execute("SELECT addresses FROM services WHERE domain='spotify.com'").fetchone()
    assert loads(sp["addresses"], []) == ["alex@example.org"]


def test_no_bodies_or_passwords_stored(tmp_path, mbox, proton_csv, chrome_csv):
    path = tmp_path / "leak.db"
    conn = db.connect(path)
    scan(conn, [mbox], [proton_csv, chrome_csv])
    rank.refresh_rankings(conn, now=NOW)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    blob = path.read_bytes()
    for secret in (b"Synthetic message body", b"From the team", b"eHh4eHh4", b"hunter2-FAKE",
                   b"FAKE-pass", b"not a login", b"synthetic-0@footprint.invalid"):
        assert secret not in blob, secret


def test_evidence_is_capped(conn, tmp_path):
    lines = []
    for i in range(80):
        lines.append(
            f"From x@shop.example.net Mon Jan 01 00:00:00 2018\n"
            f"Message-ID: <m{i}@t>\nFrom: Shop <orders@shop-example.com>\nTo: me@example.org\n"
            f"Subject: Your order #{i}\nDate: Mon, {1 + i % 28:02d} Jan {2000 + i // 28} 00:00:00 +0000\n\nbody\n\n"
        )
    p = tmp_path / "many.mbox"
    p.write_text("".join(lines))
    scan(conn, [p], [])
    sid = conn.execute("SELECT id FROM services WHERE domain='shop-example.com'").fetchone()[0]
    n = conn.execute("SELECT COUNT(*) FROM evidence WHERE service_id=?", (sid,)).fetchone()[0]
    assert 0 < n <= 25


class FakeHibp:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        assert headers["hibp-api-key"] == "test-key"
        for account, breaches in self.data.items():
            if account.replace("@", "%40") in url:
                return 200, json.dumps(breaches).encode()
        return 404, b""


BREACHES = {
    "alex.example@example.com": [
        {"Name": "MySpace", "Title": "MySpace", "Domain": "myspace.com", "BreachDate": "2008-07-01",
         "DataClasses": ["Email addresses", "Passwords", "Usernames"]},
        {"Name": "LinkedIn", "Title": "LinkedIn", "Domain": "linkedin.com", "BreachDate": "2012-05-05",
         "DataClasses": ["Email addresses", "Passwords"]},
        {"Name": "Adobe", "Title": "Adobe", "Domain": "adobe.com", "BreachDate": "2013-10-04",
         "DataClasses": ["Email addresses", "Password hints", "Passwords", "Usernames"]},
        {"Name": "SomeForum", "Title": "Some Forum", "Domain": "someforum-example.net", "BreachDate": "2016-01-01",
         "DataClasses": ["Email addresses"]},
        {"Name": "Collection1", "Title": "Collection #1", "Domain": "", "BreachDate": "2019-01-07",
         "DataClasses": ["Email addresses", "Passwords"]},
    ]
}


def test_hibp_breaches_rank_first(conn, mbox):
    scan(conn, [mbox], [])
    fake = FakeHibp(BREACHES)
    found = hibp.lookup(ME, "test-key", fetch=fake, sleep=lambda s: None)
    assert len(found) == 5 and len(fake.calls) == 2
    rank.store_breaches(conn, found)
    rank.refresh_rankings(conn, now=NOW)
    rows = rank.ranked(conn)
    top = [r["domain"] for r in rows if r["priority_tier"] == 1]
    assert set(top) == {"myspace.com", "linkedin.com", "adobe.com", "someforum-example.net"}
    assert rows[0]["priority_tier"] == 1
    forum = conn.execute("SELECT * FROM services WHERE domain='someforum-example.net'").fetchone()
    assert loads(forum["sources"], []) == ["hibp"]


def test_hibp_errors_and_retry():
    responses = iter([(429, b""), (200, b"[]")])
    slept = []
    assert hibp.lookup(["a@example.org"], "k", fetch=lambda u, h: next(responses), sleep=slept.append) == []
    assert slept  # backed off after 429
    with pytest.raises(hibp.HibpError):
        hibp.lookup(["a@example.org"], "k", fetch=lambda u, h: (401, b""), sleep=lambda s: None)
