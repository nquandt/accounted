"""Import data-broker status from delistd (https://github.com/drumandbytes/delistd).

footprint does not contact brokers. delistd sends the requests and reads the
replies; footprint reads delistd's JSON evidence export and turns each broker
into a tracker item:

    delistd export --format json -o delistd-evidence.json
    footprint import-delistd delistd-evidence.json

Only broker ids, names, websites, pipeline stages, dates and action links are
read. The export also contains your personal details (``data_subject``), the
letters sent and the brokers' replies: those fields are never read or stored.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import tracker
from .db import get_setting
from .domains import registrable

# delistd pipeline stage -> (footprint status, needs you?, what to do)
STAGE_MAP: dict[str, tuple[str, bool, str]] = {
    "email_sent": ("requested", False, "delistd sent the request; waiting for the broker."),
    "awaiting_response": ("requested", False, "Waiting for the broker's reply."),
    "form_required": ("awaiting_confirmation", True, "The broker wants a web form filled in. Do it by hand at the link."),
    "form_filled": ("requested", False, "Form submitted; waiting for the broker."),
    "awaiting_captcha": ("awaiting_confirmation", True, "Needs a CAPTCHA solved by you at the link."),
    "captcha_solved": ("requested", False, "CAPTCHA done; waiting for the broker."),
    "awaiting_confirmation": ("awaiting_confirmation", True, "Click the confirmation link the broker sent (or reply)."),
    "confirmed": ("confirmed_deleted", False, "Broker confirmed removal."),
    "no_data_held": ("confirmed_deleted", False, "Broker says it holds no data on you."),
    "failed": ("failed", True, "Sending failed in delistd (bounce or error). Check delistd."),
    "rejected": ("failed", True, "Broker refused. Consider a complaint (delistd complaint) or a manual opt-out."),
}


@dataclass
class ImportResult:
    brokers: int = 0
    created: int = 0
    changed: int = 0
    unknown_stages: set[str] = field(default_factory=set)


def _parse_time(value) -> date | None:
    if not value or not isinstance(value, str) or value.startswith("0001-"):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _latest(items: list[dict], key: str) -> dict | None:
    dated = [(i.get(key) or "", i) for i in items if isinstance(i, dict)]
    dated.sort(key=lambda t: t[0])
    return dated[-1][1] if dated else None


def import_export(conn: sqlite3.Connection, path: Path) -> ImportResult:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("brokers"), list):
        raise ValueError(f"{Path(path).name} is not a delistd JSON export (no 'brokers' list). "
                         "Create one with: delistd export --format json -o FILE")
    result = ImportResult()
    recheck_days = int(get_setting(conn, "broker_recheck_days"))

    for b in data["brokers"]:
        if not isinstance(b, dict) or not b.get("broker_id"):
            continue
        result.brokers += 1
        broker_id = str(b["broker_id"])
        name = str(b.get("broker_name") or broker_id)
        website = str(b.get("broker_website") or "")
        requests = [r for r in b.get("requests") or [] if isinstance(r, dict)]
        responses = [r for r in b.get("responses") or [] if isinstance(r, dict)]
        last_req = _latest(requests, "sent_at")
        last_resp = _latest(responses, "received_at")

        stage = str(b.get("pipeline_status") or "")
        if not stage:
            if last_req and last_req.get("status") == "failed":
                stage = "failed"
            elif last_req:
                stage = "email_sent"
        if stage and stage not in STAGE_MAP:
            result.unknown_stages.add(stage)
        status, manual, action = STAGE_MAP.get(stage, ("found", True, f"delistd stage '{stage or 'not sent'}'."))

        link = None
        if last_resp:
            link = last_resp.get("confirm_url") or last_resp.get("form_url") or None
        link = link or website or None
        if b.get("past_deadline"):
            action += " Past the legal response deadline: delistd can draft a complaint."

        existed = conn.execute("SELECT * FROM items WHERE kind='broker' AND key=?", (broker_id,)).fetchone()
        item_id = tracker.upsert_item(
            conn, "broker", broker_id, name, domain=registrable(website) if website else None,
            priority=2 if manual else 3, link=link, action=action, needs_manual=manual, source="delistd",
        )
        if existed is None:
            result.created += 1

        sent_on = _parse_time(last_req.get("sent_at")) if last_req else None
        resp_on = _parse_time(last_resp.get("received_at")) if last_resp else None
        event_day = max([d for d in (sent_on, resp_on) if d], default=None)
        current = tracker.get_item(conn, item_id)

        if status == "confirmed_deleted":
            recheck = tracker.add_days(event_day or tracker.today(), recheck_days)
            if current["status"] == "recheck" and current["recheck_on"] and current["recheck_on"] >= recheck:
                continue  # you are already re-checking this one; don't undo that
            if current["status"] != status or current["recheck_on"] != recheck:
                tracker.set_status(conn, item_id, status, note=f"delistd: {stage}", recheck_on=recheck, on=event_day)
                result.changed += 1
        elif current["status"] != status:
            tracker.set_status(conn, item_id, status, note=f"delistd: {stage or 'not sent'}", on=sent_on)
            if status == "requested" and sent_on:
                conn.execute("UPDATE items SET requested_on=? WHERE id=?", (sent_on.isoformat(), item_id))
            result.changed += 1
    conn.commit()
    return result
