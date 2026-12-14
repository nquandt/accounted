"""Plain-text, CSV and JSON views of the ranked services."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path
from typing import Iterable, TextIO

from .db import loads
from .rank import TIER_LABELS

CSV_FIELDS = [
    "rank", "priority", "reason", "name", "domain", "first_seen", "last_seen", "messages",
    "signals", "addresses", "in_password_manager", "breached", "possibly_deleted",
    "delete_url", "difficulty", "delete_email", "notes",
]


def _signals(row: sqlite3.Row) -> str:
    cats = loads(row["category_counts"], {})
    return " ".join(f"{k}:{v}" for k, v in sorted(cats.items(), key=lambda kv: -kv[1]))


def as_dicts(rows: Iterable[sqlite3.Row]) -> list[dict]:
    out = []
    for i, r in enumerate(rows, 1):
        out.append(
            {
                "rank": i,
                "priority": TIER_LABELS.get(r["priority_tier"], ""),
                "reason": r["priority_reason"] or "",
                "name": r["name"],
                "domain": r["domain"],
                "first_seen": (r["first_seen"] or "")[:10],
                "last_seen": (r["last_seen"] or "")[:10],
                "messages": r["message_count"],
                "signals": _signals(r),
                "addresses": ";".join(loads(r["addresses"], [])),
                "in_password_manager": bool(r["in_password_manager"]),
                "breached": bool(r["breached"]),
                "possibly_deleted": bool(r["possibly_deleted"]),
                "delete_url": r["jdm_url"] or "",
                "difficulty": r["jdm_difficulty"] or "",
                "delete_email": r["jdm_email"] or "",
                "notes": r["jdm_notes"] or "",
            }
        )
    return out


def _cut(text: str, width: int) -> str:
    text = str(text or "")
    return text if len(text) <= width else text[: width - 1] + "…"


def print_table(rows: list[sqlite3.Row], out: TextIO) -> None:
    items = as_dicts(rows)
    if not items:
        out.write("No services found.\n")
        return
    cols = [
        ("#", "rank", 3), ("priority", "priority", 8), ("service", "name", 20), ("domain", "domain", 22),
        ("first", "first_seen", 10), ("last", "last_seen", 10), ("msgs", "messages", 4),
        ("pm", "in_password_manager", 2), ("delete", "difficulty", 10), ("why", "reason", 34),
    ]
    out.write("  ".join(h.ljust(w) for h, _, w in cols).rstrip() + "\n")
    out.write("  ".join("-" * w for _, _, w in cols) + "\n")
    for item in items:
        cells = []
        for _, key, w in cols:
            val = item[key]
            if key == "in_password_manager":
                val = "y" if val else ""
            elif key == "difficulty":
                val = val or ("unknown" if not item["delete_url"] else "")
            cells.append(_cut(val, w).ljust(w))
        out.write("  ".join(cells).rstrip() + "\n")


def print_detail(conn: sqlite3.Connection, row: sqlite3.Row, out: TextIO) -> None:
    d = as_dicts([row])[0]
    out.write(f"{d['name']}  ({d['domain']})\n")
    out.write(f"  priority:        {d['priority']}  {d['reason']}\n")
    out.write(f"  first/last seen: {d['first_seen'] or '?'} .. {d['last_seen'] or '?'}  ({d['messages']} messages)\n")
    out.write(f"  signals:         {d['signals'] or '-'}\n")
    out.write(f"  your addresses:  {d['addresses'].replace(';', ', ') or '-'}\n")
    out.write(f"  password mgr:    {'yes' if d['in_password_manager'] else 'no'}\n")
    out.write(f"  sources:         {', '.join(loads(row['sources'], []))}\n")
    for b in loads(row["breaches"], []):
        out.write(f"  BREACH:          {b['name']} ({b['date']}) via {b['account']}: {', '.join(b['data'][:6])}\n")
    if d["delete_url"]:
        out.write(f"  delete at:       {d['delete_url']}  [{d['difficulty']}]\n")
        if d["delete_email"]:
            out.write(f"  delete by email: {d['delete_email']}\n")
        if d["notes"]:
            out.write(f"  notes:           {d['notes']}\n")
    else:
        out.write("  delete at:       not in JustDeleteMe; check the site's account settings or privacy page\n")
    ev = conn.execute(
        "SELECT date, category, subject FROM evidence WHERE service_id=? ORDER BY date", (row["id"],)
    ).fetchall()
    if ev:
        out.write("  evidence:\n")
        for e in ev:
            out.write(f"    {(e['date'] or '????-??-??')[:10]}  {e['category']:<14}  {e['subject']}\n")


def write_csv(rows: list[sqlite3.Row], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(as_dicts(rows))


def write_json(rows: list[sqlite3.Row], path: Path) -> None:
    Path(path).write_text(json.dumps(as_dicts(rows), indent=2, ensure_ascii=False), encoding="utf-8")
