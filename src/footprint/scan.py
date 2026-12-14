"""Account discovery: turn mail headers and password exports into services."""

from __future__ import annotations

import hashlib
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from . import detect
from .db import dumps, loads
from .domains import is_freemail, registrable, service_domain
from .mailsource import MessageHeaders, iter_inputs
from .pwexport import PasswordEntry, iter_password_csv

EVIDENCE_CAP = 25          # subject lines kept per service
RECENT_PER_SCAN = 8        # most recent subjects collected per service per scan


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Evidence:
    date: datetime | None
    subject: str
    category: str
    source: str


@dataclass
class Agg:
    """Everything learned about one registrable domain during one scan."""

    domain: str
    count: int = 0
    first: datetime | None = None
    last: datetime | None = None
    categories: Counter = field(default_factory=Counter)
    automated: int = 0
    names: Counter = field(default_factory=Counter)
    senders: Counter = field(default_factory=Counter)
    recipients: Counter = field(default_factory=Counter)
    # (category -> earliest/latest evidence) plus a few most recent subjects
    earliest: dict[str, Evidence] = field(default_factory=dict)
    latest: dict[str, Evidence] = field(default_factory=dict)
    recent: list[Evidence] = field(default_factory=list)

    def add(self, msg: MessageHeaders, cats: set[str]) -> None:
        self.count += 1
        if msg.date:
            self.first = min(self.first, msg.date) if self.first else msg.date
            self.last = max(self.last, msg.date) if self.last else msg.date
        for cat in cats:
            self.categories[cat] += 1
        if detect.looks_automated(msg.from_addr):
            self.automated += 1
        if msg.from_name:
            self.names[msg.from_name[:80]] += 1
        self.senders[msg.from_addr] += 1
        for rcpt in msg.to_addrs:
            self.recipients[rcpt] += 1
        if not msg.subject:
            return
        primary = _primary(cats)
        ev = Evidence(msg.date, msg.subject, primary, msg.source)
        key_date = msg.date or datetime.max.replace(tzinfo=timezone.utc)
        e = self.earliest.get(primary)
        if e is None or (e.date or datetime.max.replace(tzinfo=timezone.utc)) > key_date:
            self.earliest[primary] = ev
        lt = self.latest.get(primary)
        if lt is None or (msg.date and (lt.date is None or lt.date < msg.date)):
            self.latest[primary] = ev
        if msg.date:
            self.recent.append(ev)
            if len(self.recent) > RECENT_PER_SCAN * 4:
                self.recent.sort(key=lambda x: x.date, reverse=True)
                del self.recent[RECENT_PER_SCAN:]

    def is_service(self) -> bool:
        """Keep a domain only if something says it is a service, not a person."""
        account = any(self.categories[c] for c in detect.ACCOUNT_CATEGORIES)
        return account or self.categories[detect.NEWSLETTER] > 0 or self.automated > 0 or self.categories[detect.DELETED] > 0

    def evidence(self) -> list[Evidence]:
        seen, out = set(), []
        recent = sorted(self.recent, key=lambda x: x.date, reverse=True)[:RECENT_PER_SCAN]
        for ev in list(self.earliest.values()) + list(self.latest.values()) + recent:
            key = (_iso(ev.date), ev.subject)
            if key not in seen:
                seen.add(key)
                out.append(ev)
        return out


_CATEGORY_ORDER = (
    detect.DELETED, detect.RECEIPT, detect.SIGNUP, detect.RESET,
    detect.SECURITY, detect.TERMS, detect.NEWSLETTER,
)


def _primary(cats: set[str]) -> str:
    for cat in _CATEGORY_ORDER:
        if cat in cats:
            return cat
    return "other"


def message_key(msg: MessageHeaders) -> str:
    basis = msg.message_id or f"{msg.from_addr}|{_iso(msg.date)}|{msg.subject}"
    return hashlib.sha256(basis.encode("utf-8", "replace")).hexdigest()[:32]


# --------------------------------------------------------------- my addresses


def infer_my_addresses(delivered: Counter, recipients: Counter, total: int) -> list[str]:
    """Guess which addresses are yours from Delivered-To, else frequent To/Cc."""
    if delivered:
        floor = max(2, int(total * 0.01))
        found = [a for a, n in delivered.most_common() if n >= floor]
        if found:
            return found
    floor = max(3, int(total * 0.05))
    return [a for a, n in recipients.most_common(10) if n >= floor]


# ---------------------------------------------------------------------- scan


@dataclass
class ScanResult:
    messages_read: int = 0
    messages_new: int = 0
    duplicates: int = 0
    skipped_personal: int = 0
    services_touched: int = 0
    password_entries: int = 0
    my_addresses: list[str] = field(default_factory=list)
    inferred_addresses: bool = False


def scan(
    conn: sqlite3.Connection,
    mail_paths: Iterable[Path] = (),
    password_csvs: Iterable[Path] = (),
    my_addresses: Iterable[str] = (),
    progress: Callable[[int], None] | None = None,
) -> ScanResult:
    mail_paths = [Path(p) for p in mail_paths]
    password_csvs = [Path(p) for p in password_csvs]
    mine = {a.strip().lower() for a in my_addresses if a and "@" in a}
    result = ScanResult()

    started = _now()
    cur = conn.execute(
        "INSERT INTO scans(started_at, inputs) VALUES (?, ?)",
        (started, dumps([p.name for p in mail_paths + password_csvs])),
    )
    scan_id = cur.lastrowid

    aggs: dict[str, Agg] = {}
    delivered: Counter = Counter()
    all_recipients: Counter = Counter()

    for msg in iter_inputs(mail_paths):
        result.messages_read += 1
        if progress and result.messages_read % 5000 == 0:
            progress(result.messages_read)
        key = message_key(msg)
        if conn.execute("INSERT OR IGNORE INTO seen_messages(key) VALUES (?)", (key,)).rowcount == 0:
            result.duplicates += 1
            continue
        result.messages_new += 1
        delivered.update(msg.delivered_to)
        all_recipients.update(msg.to_addrs)

        if msg.from_addr in mine:
            continue  # mail you sent
        domain = service_domain(msg.from_addr)
        if not domain or is_freemail(domain):
            result.skipped_personal += 1
            continue
        cats = detect.classify(msg.subject, msg.bulk)
        agg = aggs.get(domain)
        if agg is None:
            agg = aggs[domain] = Agg(domain)
        agg.add(msg, cats)

    if not mine and result.messages_new:
        mine = set(infer_my_addresses(delivered, all_recipients, result.messages_new))
        result.inferred_addresses = bool(mine)
    result.my_addresses = sorted(mine)
    my_domains = {registrable(a) for a in mine} - {None}
    my_domains = {d for d in my_domains if not is_freemail(d)}

    for domain, agg in aggs.items():
        if domain in my_domains:
            continue  # your own custom domain
        if agg.senders and all(s in mine for s in agg.senders):
            continue
        if not agg.is_service():
            result.skipped_personal += agg.count
            continue
        _merge_mail_agg(conn, agg, mine)
        result.services_touched += 1

    for csv_path in password_csvs:
        for entry in iter_password_csv(csv_path):
            result.password_entries += 1
            _merge_password_entry(conn, entry)

    conn.execute(
        "UPDATE scans SET finished_at=?, messages_read=?, messages_new=?, services_touched=? WHERE id=?",
        (_now(), result.messages_read, result.messages_new, result.services_touched, scan_id),
    )
    conn.commit()
    return result


def _get_or_create(conn: sqlite3.Connection, domain: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM services WHERE domain = ?", (domain,)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO services(domain, name, updated_at) VALUES (?, ?, ?)",
            (domain, domain, _now()),
        )
        row = conn.execute("SELECT * FROM services WHERE domain = ?", (domain,)).fetchone()
    return row


def _min(a: str | None, b: str | None) -> str | None:
    return min(x for x in (a, b) if x) if (a or b) else None


def _max(a: str | None, b: str | None) -> str | None:
    return max(x for x in (a, b) if x) if (a or b) else None


def _merge_mail_agg(conn: sqlite3.Connection, agg: Agg, mine: set[str]) -> None:
    row = _get_or_create(conn, agg.domain)
    cats = Counter(loads(row["category_counts"], {}))
    cats.update(agg.categories)
    names = Counter(loads(row["name_votes"], {}))
    names.update(agg.names)
    addresses = set(loads(row["addresses"], []))
    if mine:
        addresses |= {a for a in agg.recipients if a in mine}
    else:
        addresses |= {a for a, _ in agg.recipients.most_common(3)}
    sources = set(loads(row["sources"], []))
    sources.add("mail")
    conn.execute(
        """UPDATE services SET first_seen=?, last_seen=?, message_count=message_count+?,
           category_counts=?, name_votes=?, addresses=?, sources=?, updated_at=? WHERE id=?""",
        (
            _min(row["first_seen"], _iso(agg.first)),
            _max(row["last_seen"], _iso(agg.last)),
            agg.count,
            dumps(dict(cats)),
            dumps(dict(names.most_common(20))),
            dumps(sorted(addresses)),
            dumps(sorted(sources)),
            _now(),
            row["id"],
        ),
    )
    conn.executemany(
        "INSERT OR IGNORE INTO evidence(service_id, date, subject, category, source) VALUES (?,?,?,?,?)",
        [(row["id"], _iso(e.date), e.subject, e.category, e.source) for e in agg.evidence()],
    )
    _prune_evidence(conn, row["id"])


def _prune_evidence(conn: sqlite3.Connection, service_id: int) -> None:
    rows = conn.execute(
        "SELECT id, date, category FROM evidence WHERE service_id=? ORDER BY date", (service_id,)
    ).fetchall()
    if len(rows) <= EVIDENCE_CAP:
        return
    keep: set[int] = set()
    by_cat: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r)
    for cat_rows in by_cat.values():  # earliest and latest of each kind
        keep.add(cat_rows[0]["id"])
        keep.add(cat_rows[-1]["id"])
    for r in reversed(rows):  # then the most recent
        if len(keep) >= EVIDENCE_CAP:
            break
        keep.add(r["id"])
    drop = [(r["id"],) for r in rows if r["id"] not in keep]
    conn.executemany("DELETE FROM evidence WHERE id=?", drop)


def _merge_password_entry(conn: sqlite3.Connection, entry: PasswordEntry) -> None:
    row = _get_or_create(conn, entry.domain)
    usernames = set(loads(row["pm_usernames"], []))
    if entry.username:
        usernames.add(entry.username)
    addresses = set(loads(row["addresses"], []))
    if "@" in entry.username:
        addresses.add(entry.username.lower())
    sources = set(loads(row["sources"], []))
    sources.add("password_manager")
    created = _iso(entry.created)
    conn.execute(
        """UPDATE services SET in_password_manager=1, pm_usernames=?, addresses=?, sources=?,
           first_seen=?, updated_at=? WHERE id=?""",
        (
            dumps(sorted(usernames)),
            dumps(sorted(addresses)),
            dumps(sorted(sources)),
            _min(row["first_seen"], created),
            _now(),
            row["id"],
        ),
    )
