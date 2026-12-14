"""Enrich services with deletion info and breach data, then rank them.

Ranking (highest first):
  1. breached       - the domain appears in a Have I Been Pwned breach of your address
  2. payment        - receipts/invoices/orders seen (likely payment details on file)
  3. dormant        - no mail for ``dormant_years`` or more
  4. other
  5. closed?        - the latest mail looks like an account-deletion confirmation
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import detect
from .db import dumps, loads
from .domains import registrable
from .hibp import Breach
from .jdm import JdmIndex, default_index

TIER_LABELS = {1: "breached", 2: "payment", 3: "dormant", 4: "other", 5: "closed?"}


def _clean_name(name: str) -> str:
    name = name.strip().strip('"').strip()
    for sep in (" via ", " | ", " - ", " — "):
        if sep in name:
            name = name.split(sep)[0].strip()
    return name


def pick_name(domain: str, votes: dict[str, int], jdm_name: str | None) -> str:
    if jdm_name:
        return jdm_name
    best = Counter({_clean_name(k): 0 for k in votes})
    for k, v in votes.items():
        best[_clean_name(k)] += v
    best.pop("", None)
    if best:
        return best.most_common(1)[0][0]
    return domain.split(".")[0].capitalize()


def store_breaches(conn: sqlite3.Connection, breaches: list[Breach]) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.executemany(
        """INSERT OR REPLACE INTO hibp_breaches(account, name, title, domain, breach_date, data_classes, checked_at)
           VALUES (?,?,?,?,?,?,?)""",
        [(b.account, b.name, b.title, b.domain, b.breach_date, dumps(b.data_classes), now) for b in breaches],
    )
    # Breached services you have no mail for still deserve a row.
    for b in breaches:
        domain = registrable(b.domain) if b.domain else None
        if not domain:
            continue
        row = conn.execute("SELECT id, sources, addresses FROM services WHERE domain=?", (domain,)).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO services(domain, name, sources, addresses, updated_at) VALUES (?,?,?,?,?)",
                (domain, b.title or domain, dumps(["hibp"]), dumps([b.account]), now),
            )
        else:
            sources = set(loads(row["sources"], [])) | {"hibp"}
            addresses = set(loads(row["addresses"], [])) | {b.account}
            conn.execute(
                "UPDATE services SET sources=?, addresses=? WHERE id=?",
                (dumps(sorted(sources)), dumps(sorted(addresses)), row["id"]),
            )
    conn.commit()


def refresh_rankings(
    conn: sqlite3.Connection,
    jdm: JdmIndex | None = None,
    dormant_years: float = 2.0,
    now: datetime | None = None,
) -> None:
    jdm = jdm or default_index()
    now = now or datetime.now(timezone.utc)
    dormant_cutoff = (now - timedelta(days=365.25 * dormant_years)).isoformat(timespec="seconds")

    breaches_by_domain: dict[str, list[dict]] = {}
    for b in conn.execute("SELECT * FROM hibp_breaches"):
        dom = registrable(b["domain"]) if b["domain"] else None
        if dom:
            breaches_by_domain.setdefault(dom, []).append(
                {"name": b["title"], "date": b["breach_date"], "account": b["account"],
                 "data": loads(b["data_classes"], [])}
            )

    for row in conn.execute("SELECT * FROM services").fetchall():
        entry = jdm.lookup(row["domain"])
        cats = Counter(loads(row["category_counts"], {}))
        breaches = breaches_by_domain.get(row["domain"], [])
        last_seen = row["last_seen"]

        latest_deleted = conn.execute(
            "SELECT MAX(date) FROM evidence WHERE service_id=? AND category=?", (row["id"], detect.DELETED)
        ).fetchone()[0]
        latest_other = conn.execute(
            "SELECT MAX(date) FROM evidence WHERE service_id=? AND category NOT IN (?, ?)",
            (row["id"], detect.DELETED, detect.NEWSLETTER),
        ).fetchone()[0]
        possibly_deleted = bool(latest_deleted and (not latest_other or latest_deleted >= latest_other))

        account_signals = sum(cats[c] for c in detect.ACCOUNT_CATEGORIES)
        if possibly_deleted:
            tier, reason = 5, "a deletion/closure confirmation is the latest account mail"
            if breaches:
                reason += "; also in breach: " + ", ".join(sorted({b["name"] for b in breaches}))
        elif breaches:
            names = ", ".join(sorted({b["name"] for b in breaches}))
            tier, reason = 1, f"in breach: {names}"
        elif cats[detect.RECEIPT]:
            tier, reason = 2, f"{cats[detect.RECEIPT]} receipt/order/billing mail(s)"
        elif last_seen and last_seen < dormant_cutoff:
            tier, reason = 3, f"no mail since {last_seen[:10]}"
        else:
            tier, reason = 4, ""

        # Within a tier: stronger evidence of an account first, then older last contact.
        score = account_signals * 2 + (5 if row["in_password_manager"] else 0)
        if account_signals == 0 and not row["in_password_manager"]:
            score -= 3  # newsletter only: maybe just a mailing list
        if last_seen:
            try:
                age_years = (now - datetime.fromisoformat(last_seen)).days / 365.25
                score += min(age_years, 15)
            except ValueError:
                pass

        conn.execute(
            """UPDATE services SET name=?, jdm_name=?, jdm_url=?, jdm_difficulty=?, jdm_notes=?, jdm_email=?,
               breached=?, breaches=?, possibly_deleted=?, priority_tier=?, priority_reason=?, score=?
               WHERE id=?""",
            (
                pick_name(row["domain"], loads(row["name_votes"], {}), entry.name if entry else None),
                entry.name if entry else None,
                entry.url if entry else None,
                entry.difficulty if entry else None,
                entry.notes if entry else None,
                entry.email if entry else None,
                1 if breaches else 0,
                dumps(breaches),
                1 if possibly_deleted else 0,
                tier,
                reason,
                round(score, 2),
                row["id"],
            ),
        )
    conn.commit()


def ranked(conn: sqlite3.Connection, include_newsletters: bool = True) -> list[sqlite3.Row]:
    rows = conn.execute(
        "SELECT * FROM services ORDER BY priority_tier ASC, score DESC, domain ASC"
    ).fetchall()
    if include_newsletters:
        return rows
    out = []
    for r in rows:
        cats = loads(r["category_counts"], {})
        if r["in_password_manager"] or r["breached"] or any(cats.get(c) for c in detect.ACCOUNT_CATEGORIES):
            out.append(r)
    return out
