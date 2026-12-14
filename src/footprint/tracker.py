"""Module 2: one list of things to do, across accounts, brokers, Google
"Results about you" removals and manual tasks (credit freezes, IRS IP PIN...).

Status flow::

    found -> requested -> awaiting_confirmation -> confirmed_deleted
                                                \\-> failed
    confirmed_deleted --(recheck_on passes)--> recheck

``recheck`` means "go and verify the removal stuck" (brokers re-list people).
"""

from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from . import detect
from .db import get_setting, loads

KINDS = ("account", "broker", "google_results", "manual")
KIND_LABELS = {
    "account": "Account",
    "broker": "Data broker",
    "google_results": "Google result",
    "manual": "Manual task",
}
STATUSES = ("found", "requested", "awaiting_confirmation", "confirmed_deleted", "failed", "recheck")
STATUS_LABELS = {
    "found": "found",
    "requested": "requested",
    "awaiting_confirmation": "awaiting confirmation",
    "confirmed_deleted": "confirmed deleted",
    "failed": "failed",
    "recheck": "re-check",
}
OPEN_STATUSES = ("found", "requested", "awaiting_confirmation", "recheck")
SELF_SERVE = ("easy", "medium")  # JustDeleteMe difficulties with a delete button/page


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today() -> date:
    return datetime.now(timezone.utc).date()


def add_days(day: date | str, days: int) -> str:
    if isinstance(day, str):
        day = date.fromisoformat(day[:10])
    return (day + timedelta(days=days)).isoformat()


# ----------------------------------------------------------------- creation


def upsert_item(
    conn: sqlite3.Connection,
    kind: str,
    key: str,
    title: str,
    *,
    domain: str | None = None,
    service_id: int | None = None,
    priority: int = 3,
    link: str | None = None,
    action: str | None = None,
    needs_manual: bool = False,
    source: str = "manual",
    status: str | None = None,
    update_existing: bool = True,
) -> int:
    """Create an item, or refresh the descriptive fields of an existing one.

    An existing item's status, notes and dates are left alone unless
    ``status`` is given.
    """
    if kind not in KINDS:
        raise ValueError(f"Unknown kind {kind!r}")
    if status is not None and status not in STATUSES:
        raise ValueError(f"Unknown status {status!r}")
    ts = now_iso()
    row = conn.execute("SELECT * FROM items WHERE kind=? AND key=?", (kind, key)).fetchone()
    if row is None:
        cur = conn.execute(
            """INSERT INTO items(kind, key, title, domain, service_id, status, priority, link, action,
               needs_manual, source, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (kind, key, title, domain, service_id, status or "found", priority, link, action,
             int(needs_manual), source, ts, ts),
        )
        item_id = cur.lastrowid
        log_event(conn, item_id, None, status or "found", f"added ({source})")
        return item_id
    if update_existing:
        conn.execute(
            """UPDATE items SET title=?, domain=?, service_id=COALESCE(?, service_id), priority=?, link=?,
               action=?, needs_manual=?, updated_at=? WHERE id=?""",
            (title, domain, service_id, priority, link, action, int(needs_manual), ts, row["id"]),
        )
    if status is not None and status != row["status"]:
        set_status(conn, row["id"], status, note=f"from {source}")
    return row["id"]


def log_event(conn: sqlite3.Connection, item_id: int, old: str | None, new: str | None, note: str = "") -> None:
    conn.execute(
        "INSERT INTO item_events(item_id, at, from_status, to_status, note) VALUES (?,?,?,?,?)",
        (item_id, now_iso(), old, new, note),
    )


def set_status(
    conn: sqlite3.Connection,
    item_id: int,
    status: str,
    note: str = "",
    recheck_on: str | None = None,
    on: date | None = None,
) -> None:
    """Change an item's status, keeping the dates that go with it consistent."""
    if status not in STATUSES:
        raise ValueError(f"Unknown status {status!r}")
    row = conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    if row is None:
        raise KeyError(item_id)
    day = on or today()
    fields: dict[str, object] = {"status": status, "updated_at": now_iso()}
    if status == "requested":
        fields["requested_on"] = row["requested_on"] or day.isoformat()
        fields["due_on"] = add_days(day, int(get_setting(conn, "request_followup_days")))
    elif status == "confirmed_deleted":
        fields["due_on"] = None
        if recheck_on:
            fields["recheck_on"] = recheck_on
        elif row["kind"] == "broker":
            fields["recheck_on"] = add_days(day, int(get_setting(conn, "broker_recheck_days")))
    elif status == "found":
        fields["due_on"] = None
    if recheck_on and status != "confirmed_deleted":
        fields["recheck_on"] = recheck_on
    sets = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE items SET {sets} WHERE id=?", (*fields.values(), item_id))
    if status != row["status"] or note:
        log_event(conn, item_id, row["status"], status, note)
    conn.commit()


def set_notes(conn: sqlite3.Connection, item_id: int, notes: str) -> None:
    conn.execute("UPDATE items SET notes=?, updated_at=? WHERE id=?", (notes[:20000], now_iso(), item_id))
    conn.commit()


def delete_item(conn: sqlite3.Connection, item_id: int) -> None:
    conn.execute("DELETE FROM items WHERE id=?", (item_id,))
    conn.commit()


def refresh_due(conn: sqlite3.Connection, on: date | None = None) -> int:
    """Move confirmed items whose re-check date has passed to ``recheck``."""
    day = (on or today()).isoformat()
    rows = conn.execute(
        "SELECT id FROM items WHERE status='confirmed_deleted' AND recheck_on IS NOT NULL AND recheck_on <= ?",
        (day,),
    ).fetchall()
    for r in rows:
        set_status(conn, r["id"], "recheck", note="re-check date reached")
    return len(rows)


# ------------------------------------------------------------ from services


def needs_request(service: sqlite3.Row) -> bool:
    """True if the service has no self-serve delete button (so a request email is the way)."""
    return bool(service["jdm_email"]) or (service["jdm_difficulty"] or "") not in SELF_SERVE


def account_action(service: sqlite3.Row) -> tuple[str | None, str, bool]:
    """(link, action text, needs_manual) for an account item.

    ``needs_manual`` flags accounts with no self-serve delete page: support
    tickets, ID checks or legal requests. Self-serve ones still need you to log
    in, but that is the normal case and not worth a flag.
    """
    difficulty = service["jdm_difficulty"] or ""
    link = service["jdm_url"] or None
    if not link:
        return (f"https://{service['domain']}", "Not in JustDeleteMe: find account settings or the privacy page, "
                "or draft a deletion request.", True)
    if difficulty == "impossible":
        return (link, "JustDeleteMe says the account cannot be deleted. Draft a privacy-law request, "
                "or remove what you can and change the email address.", True)
    if needs_request(service):
        how = f"by email to {service['jdm_email']}" if service["jdm_email"] else "via support / request"
        return link, f"Deletion is {difficulty or 'unclear'} ({how}). Draft a deletion request.", True
    return link, f"Log in and delete the account ({difficulty}).", False


def sync_from_services(conn: sqlite3.Connection, include_newsletters: bool = False) -> int:
    """Create (or refresh) an ``account`` item for every discovered service."""
    rows = conn.execute("SELECT * FROM services").fetchall()
    n = 0
    for s in rows:
        cats = loads(s["category_counts"], {})
        account_like = (
            s["in_password_manager"] or s["breached"] or any(cats.get(c) for c in detect.ACCOUNT_CATEGORIES)
        )
        if not account_like and not include_newsletters:
            continue
        link, action, manual = account_action(s)
        if s["possibly_deleted"]:
            action = "Mail suggests this account was already closed. Verify, then mark confirmed deleted. " + action
        existed = conn.execute("SELECT 1 FROM items WHERE kind='account' AND key=?", (s["domain"],)).fetchone()
        upsert_item(
            conn, "account", s["domain"], s["name"], domain=s["domain"], service_id=s["id"],
            priority=s["priority_tier"] or 4, link=link, action=action, needs_manual=manual, source="scan",
        )
        n += 0 if existed else 1
    conn.commit()
    return n


# ------------------------------------------------------------- manual tasks

# Generic US identity-protection tasks. Nothing here is specific to anyone.
DEFAULT_MANUAL_TASKS = [
    ("freeze-equifax", "Freeze credit at Equifax", "https://www.equifax.com/personal/credit-report-services/credit-freeze/",
     "Create an account and place a free security freeze. Keep the PIN/login safe.", 1),
    ("freeze-experian", "Freeze credit at Experian", "https://www.experian.com/freeze/center.html",
     "Place a free security freeze.", 1),
    ("freeze-transunion", "Freeze credit at TransUnion", "https://www.transunion.com/credit-freeze",
     "Place a free security freeze.", 1),
    ("freeze-innovis", "Freeze credit at Innovis", "https://www.innovis.com/personal/securityFreeze",
     "The 'fourth' bureau. Place a free security freeze.", 2),
    ("freeze-chexsystems", "Freeze ChexSystems report", "https://www.chexsystems.com/security-freeze/place-freeze",
     "Stops new bank accounts being opened in your name.", 2),
    ("freeze-nctue", "Freeze NCTUE report", "https://www.nctue.com/consumers",
     "Utility/telecom exchange. Place a security freeze.", 3),
    ("irs-ip-pin", "Get an IRS Identity Protection PIN", "https://www.irs.gov/identity-theft-fraud-scams/get-an-identity-protection-pin",
     "Prevents someone else filing a tax return with your SSN. A new PIN is issued every year.", 1),
    ("optout-prescreen", "Opt out of prescreened credit offers", "https://www.optoutprescreen.com/",
     "Five-year opt-out online; permanent opt-out needs a signed form by post.", 3),
    ("dmachoice", "Opt out of direct-mail marketing", "https://www.dmachoice.org/",
     "Reduces marketing mail.", 4),
    ("google-results-about-you", "Set up Google 'Results about you'", "https://myactivity.google.com/results-about-you",
     "Add your contact details so Google alerts you, then add each result you want removed here as a Google result item.", 2),
]


def add_default_tasks(conn: sqlite3.Connection) -> int:
    n = 0
    for key, title, link, action, prio in DEFAULT_MANUAL_TASKS:
        if conn.execute("SELECT 1 FROM items WHERE kind='manual' AND key=?", (key,)).fetchone():
            continue
        upsert_item(conn, "manual", key, title, priority=prio, link=link, action=action,
                    needs_manual=True, source="template")
        n += 1
    conn.commit()
    return n


def add_google_result(conn: sqlite3.Connection, url: str, title: str = "") -> int:
    item_id = upsert_item(
        conn, "google_results", url.strip(), title.strip() or url.strip(), priority=3,
        link="https://myactivity.google.com/results-about-you",
        action="Request removal in Google 'Results about you', then track Google's decision here.",
        needs_manual=True, source="manual",
    )
    conn.commit()
    return item_id


# ------------------------------------------------------------------ queries


def list_items(
    conn: sqlite3.Connection,
    kind: str | None = None,
    status: str | None = None,
    query: str | None = None,
    open_only: bool = False,
) -> list[sqlite3.Row]:
    where, params = [], []
    if kind:
        where.append("kind=?")
        params.append(kind)
    if status:
        where.append("status=?")
        params.append(status)
    if open_only:
        where.append(f"status IN ({','.join('?' * len(OPEN_STATUSES))})")
        params.extend(OPEN_STATUSES)
    if query:
        where.append("(title LIKE ? OR domain LIKE ? OR notes LIKE ? OR key LIKE ?)")
        params.extend([f"%{query}%"] * 4)
    sql = "SELECT * FROM items"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY priority ASC, updated_at DESC"
    return conn.execute(sql, params).fetchall()


def get_item(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()


def events(conn: sqlite3.Connection, item_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM item_events WHERE item_id=? ORDER BY id DESC", (item_id,)).fetchall()


@dataclass
class NextAction:
    item: sqlite3.Row
    reason: str
    rank: tuple


def next_actions(conn: sqlite3.Connection, limit: int = 10, on: date | None = None) -> list[NextAction]:
    """The most useful things to do next.

    Order: re-checks due, confirmation links waiting, overdue follow-ups, then
    untouched items by priority (breached accounts and credit freezes first).
    """
    day = (on or today()).isoformat()
    refresh_due(conn, on)
    out: list[NextAction] = []
    for it in list_items(conn, open_only=True):
        st = it["status"]
        if st == "recheck":
            out.append(NextAction(it, "Re-check: confirm you are still removed", (0, it["priority"])))
        elif st == "awaiting_confirmation":
            out.append(NextAction(it, it["action"] or "Confirm the request (click the link / fill the form)",
                                  (1, it["priority"])))
        elif st == "requested" and it["due_on"] and it["due_on"] <= day:
            out.append(NextAction(it, f"Follow up: no answer since {it['requested_on'] or '?'}", (2, it["priority"])))
        elif st == "found":
            out.append(NextAction(it, it["action"] or "Start", (3, it["priority"], it["kind"] != "manual")))
    out.sort(key=lambda a: a.rank)
    return out[:limit]


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute("SELECT status, COUNT(*) FROM items GROUP BY status").fetchall()
    return {r[0]: r[1] for r in rows}


# ------------------------------------------------------------------- export

CSV_FIELDS = ["id", "kind", "title", "domain", "status", "priority", "needs_manual", "link", "action",
              "requested_on", "due_on", "recheck_on", "notes", "source", "created_at", "updated_at"]


def export_csv(rows: Iterable[sqlite3.Row], path_or_file) -> None:
    def write(fh):
        w = csv.writer(fh)
        w.writerow(CSV_FIELDS)
        for r in rows:
            w.writerow([r[f] for f in CSV_FIELDS])

    if isinstance(path_or_file, (str, Path)):
        with open(path_or_file, "w", newline="", encoding="utf-8") as fh:
            write(fh)
    else:
        write(path_or_file)
