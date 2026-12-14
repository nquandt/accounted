from datetime import date

import pytest

from footprint import db, delistd, rank, tracker
from footprint.scan import scan

TODAY = date(2026, 12, 14)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


@pytest.fixture
def delistd_json():
    from pathlib import Path
    return Path(__file__).parent / "fixtures" / "delistd_export.json"


def by_key(conn, kind):
    return {r["key"]: r for r in conn.execute("SELECT * FROM items WHERE kind=?", (kind,))}


def test_status_flow_and_events(conn):
    i = tracker.upsert_item(conn, "manual", "t1", "Task")
    tracker.set_status(conn, i, "requested", on=date(2026, 1, 1))
    it = tracker.get_item(conn, i)
    assert it["requested_on"] == "2026-01-01" and it["due_on"] == "2026-02-15"  # +45 days
    tracker.set_status(conn, i, "confirmed_deleted", recheck_on="2026-06-01")
    it = tracker.get_item(conn, i)
    assert it["due_on"] is None and it["recheck_on"] == "2026-06-01"
    assert tracker.refresh_due(conn, on=date(2026, 6, 1)) == 1
    assert tracker.get_item(conn, i)["status"] == "recheck"
    hist = [(e["from_status"], e["to_status"]) for e in tracker.events(conn, i)]
    assert hist[0] == ("confirmed_deleted", "recheck") and hist[-1] == (None, "found")
    with pytest.raises(ValueError):
        tracker.set_status(conn, i, "bogus")


def test_broker_confirm_sets_90_day_recheck(conn):
    i = tracker.upsert_item(conn, "broker", "b", "Broker")
    tracker.set_status(conn, i, "confirmed_deleted", on=date(2026, 1, 1))
    assert tracker.get_item(conn, i)["recheck_on"] == "2026-04-01"
    db.set_setting(conn, "broker_recheck_days", "30")
    tracker.set_status(conn, i, "confirmed_deleted", on=date(2026, 1, 1))
    assert tracker.get_item(conn, i)["recheck_on"] == "2026-01-31"


def test_sync_from_services_and_defaults(conn, mbox, proton_csv):
    scan(conn, [mbox], [proton_csv])
    rank.refresh_rankings(conn)
    n = tracker.sync_from_services(conn)
    items = by_key(conn, "account")
    assert n == len(items) and "spotify.com" in items and "medium.com" not in items  # newsletter-only skipped
    assert items["spotify.com"]["link"].startswith("https://support.spotify.com")
    assert items["tinyrecipe-example-app.com"]["needs_manual"] == 1
    assert items["dropbox.com"]["needs_manual"] == 0  # easy self-serve delete
    assert "already closed" in items["evernote.com"]["action"]
    assert tracker.sync_from_services(conn) == 0  # idempotent
    # user's status survives a re-sync
    tracker.set_status(conn, items["spotify.com"]["id"], "requested")
    tracker.sync_from_services(conn)
    assert by_key(conn, "account")["spotify.com"]["status"] == "requested"

    assert tracker.add_default_tasks(conn) == len(tracker.DEFAULT_MANUAL_TASKS)
    assert tracker.add_default_tasks(conn) == 0
    assert all(r["link"].startswith("https://") for r in by_key(conn, "manual").values())


def test_next_actions_order(conn):
    a = tracker.upsert_item(conn, "account", "a.example", "Found account", priority=1)
    b = tracker.upsert_item(conn, "broker", "b", "Waiting broker")
    tracker.set_status(conn, b, "awaiting_confirmation")
    c = tracker.upsert_item(conn, "broker", "c", "Recheck broker")
    tracker.set_status(conn, c, "confirmed_deleted", on=date(2026, 1, 1))
    d = tracker.upsert_item(conn, "account", "d.example", "Overdue request", priority=4)
    tracker.set_status(conn, d, "requested", on=date(2026, 10, 1))
    e = tracker.upsert_item(conn, "account", "e.example", "Done", priority=1)
    tracker.set_status(conn, e, "confirmed_deleted")
    acts = tracker.next_actions(conn, 10, on=TODAY)
    assert [x.item["id"] for x in acts] == [c, b, d, a]
    assert "Follow up" in acts[2].reason


def test_list_filter_and_csv(conn, tmp_path):
    tracker.upsert_item(conn, "manual", "x", "Freeze credit")
    tracker.upsert_item(conn, "google_results", "https://e.example/p", "A result")
    assert len(tracker.list_items(conn, kind="manual")) == 1
    assert len(tracker.list_items(conn, query="freeze")) == 1
    out = tmp_path / "items.csv"
    tracker.export_csv(tracker.list_items(conn), out)
    lines = out.read_text().splitlines()
    assert lines[0].startswith("id,kind,title") and len(lines) == 3


def test_import_delistd(conn, delistd_json, tmp_path):
    res = delistd.import_export(conn, delistd_json)
    assert res.brokers == 9 and res.created == 9 and not res.unknown_stages
    b = by_key(conn, "broker")
    assert b["spokeo"]["status"] == "confirmed_deleted" and b["spokeo"]["recheck_on"] == "2026-10-30"
    assert b["intelius"]["status"] == "confirmed_deleted" and b["intelius"]["recheck_on"] == "2027-03-01"
    assert b["been-verified"]["status"] == "awaiting_confirmation"
    assert b["been-verified"]["link"] == "https://www.beenverified.com/confirm/abc123"
    assert b["whitepages"]["needs_manual"] == 1 and "suppression" in b["whitepages"]["link"]
    assert b["peoplefinders"]["status"] == "awaiting_confirmation" and "CAPTCHA" in b["peoplefinders"]["action"]
    assert b["radaris"]["status"] == "requested" and b["radaris"]["requested_on"] == "2026-12-01"
    assert b["mylife"]["status"] == "failed"
    assert b["oldbroker"]["status"] == "failed"
    assert "deadline" in b["slowbroker"]["action"]
    assert b["spokeo"]["domain"] == "spokeo.com"

    # re-check flow: after 90 days Spokeo needs re-checking
    tracker.refresh_due(conn, on=TODAY)
    assert by_key(conn, "broker")["spokeo"]["status"] == "recheck"
    # re-importing the same export doesn't undo the re-check or duplicate items
    res2 = delistd.import_export(conn, delistd_json)
    assert res2.created == 0
    assert by_key(conn, "broker")["spokeo"]["status"] == "recheck"
    assert by_key(conn, "broker")["radaris"]["status"] == "requested"


def test_import_delistd_never_stores_personal_data(tmp_path, delistd_json):
    path = tmp_path / "leak.db"
    c = db.connect(path)
    delistd.import_export(c, delistd_json)
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.close()
    blob = path.read_bytes()
    for secret in (b"Alex Example", b"1990-01-01", b"Example Street", b"555 0100", b"SECRET-LETTER", b"SECRET-REPLY"):
        assert secret not in blob, secret


def test_import_delistd_rejects_other_json(conn, tmp_path):
    p = tmp_path / "x.json"
    p.write_text('{"hello": 1}')
    with pytest.raises(ValueError):
        delistd.import_export(conn, p)
