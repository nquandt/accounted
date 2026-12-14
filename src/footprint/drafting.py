"""Module 3: draft account-deletion requests. Never sends anything.

A draft is stored as a template name plus non-personal parameters (recipient,
the account's email address, username). The text is rendered on demand from
your encrypted profile, so your name is never written to the database. You
can save drafts as .eml files or open them in your mail app; sending is a
separate, explicitly approved step (see ``sender``).

The letters are starting points, not legal advice. State privacy laws only
cover businesses above certain size/data thresholds, so every letter asks the
company to delete the account anyway if the law does not apply to it.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from urllib.parse import quote

from . import paths, tracker
from .db import loads
from .profile import Profile


@dataclass(frozen=True)
class StateLaw:
    name: str
    days: int


# US states with a comprehensive consumer privacy law that includes a right to
# delete, in force by 2026. Response deadlines are the statutory first period.
# Check this table against current law before relying on it; PRs welcome.
US_STATE_LAWS: dict[str, StateLaw] = {
    "CA": StateLaw("California Consumer Privacy Act (Cal. Civ. Code § 1798.105)", 45),
    "VA": StateLaw("Virginia Consumer Data Protection Act", 45),
    "CO": StateLaw("Colorado Privacy Act", 45),
    "CT": StateLaw("Connecticut Data Privacy Act", 45),
    "UT": StateLaw("Utah Consumer Privacy Act", 45),
    "TX": StateLaw("Texas Data Privacy and Security Act", 45),
    "OR": StateLaw("Oregon Consumer Privacy Act", 45),
    "MT": StateLaw("Montana Consumer Data Privacy Act", 45),
    "IA": StateLaw("Iowa Consumer Data Protection Act", 90),
    "DE": StateLaw("Delaware Personal Data Privacy Act", 45),
    "NH": StateLaw("New Hampshire Privacy Act", 45),
    "NJ": StateLaw("New Jersey Data Privacy Act", 45),
    "NE": StateLaw("Nebraska Data Privacy Act", 45),
    "TN": StateLaw("Tennessee Information Protection Act", 45),
    "MN": StateLaw("Minnesota Consumer Data Privacy Act", 45),
    "MD": StateLaw("Maryland Online Data Privacy Act", 45),
    "IN": StateLaw("Indiana Consumer Data Protection Act", 45),
    "KY": StateLaw("Kentucky Consumer Data Protection Act", 45),
    "RI": StateLaw("Rhode Island Data Transparency and Privacy Protection Act", 45),
}

US_STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "the District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
    "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
    "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}

# EU/EEA + UK + CH: use the GDPR-style letter.
GDPR_COUNTRIES = set(
    "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE IS LI NO GB UK CH".split()
)

TEMPLATES = ("auto", "generic", "us-state", "gdpr")


def choose_template(profile: Profile) -> str:
    country = (profile.country or "US").upper()
    if country in ("US", "USA"):
        return "us-state" if (profile.state or "").upper() in US_STATE_LAWS else "generic"
    if country in GDPR_COUNTRIES:
        return "gdpr"
    return "generic"


def template_label(template: str, profile: Profile | None) -> str:
    if template == "us-state" and profile:
        law = US_STATE_LAWS.get((profile.state or "").upper())
        return f"US state law ({law.name.split(' (')[0]})" if law else "US state law"
    return {"generic": "Generic request", "gdpr": "GDPR Article 17", "us-state": "US state law"}.get(template, template)


# ------------------------------------------------------------------ render

SUBJECT = "Request to delete my account and personal data"


@dataclass
class Rendered:
    to_addr: str
    from_addr: str
    subject: str
    body: str


def render(
    template: str, profile: Profile, service_name: str, account_email: str, username: str = "", to_addr: str = ""
) -> Rendered:
    if not profile.full_name:
        raise ValueError("Your profile has no name yet: run 'footprint profile edit'.")
    if template == "auto":
        template = choose_template(profile)
    if template not in TEMPLATES:
        raise ValueError(f"Unknown template {template!r}; choose from {', '.join(TEMPLATES)}")

    ident = [f"- Email address on the account: {account_email}" if account_email else None,
             f"- Username: {username}" if username else None]
    ident_text = "\n".join(i for i in ident if i) or "- (the account registered to the email address I am writing from)"

    paras = [f"Hello {service_name} team,"]
    law_para = ""
    deadline = ""
    if template == "us-state":
        state = (profile.state or "").upper()
        law = US_STATE_LAWS.get(state)
        if law is None:
            raise ValueError(f"No state privacy law on file for state {state!r}; use the generic template.")
        law_para = (
            f"I am a resident of {US_STATE_NAMES.get(state, state)}. Under the {law.name}, I have the right to "
            f"request that you delete personal data you have collected about me, and I am exercising that right. "
            f"If that law does not apply to your business, please treat this as a request to delete my account "
            f"and data anyway."
        )
        deadline = f"Please confirm when this is done, and in any case respond within {law.days} days as the law requires."
    elif template == "gdpr":
        law_para = (
            "Under Article 17 of the General Data Protection Regulation (or the equivalent national law, "
            "such as the UK GDPR), I am exercising my right to erasure of all personal data you hold about me."
        )
        deadline = "Please confirm when this is done, and in any case respond within one month as Article 12(3) requires."
    else:
        deadline = "Please confirm by email when this is done."

    paras.append(
        f"I am asking you to close my {service_name} account and delete the personal data associated with it.\n\n"
        f"Account details:\n{ident_text}"
    )
    if law_para:
        paras.append(law_para)
    paras.append(
        "Specifically, please:\n"
        "1. Delete the account and all personal data linked to it, including data held by your service providers.\n"
        "2. Stop any marketing to me and remove me from mailing lists.\n"
        "3. Cancel any stored payment methods and subscriptions without charge."
    )
    paras.append(
        deadline + " If you need to verify that this request comes from me, reply to this email and tell me "
        "what you need; please do not ask for more information than is necessary for that."
    )
    paras.append(f"Thank you,\n{profile.full_name}")
    body = "\n\n".join(_wrap(p) for p in paras) + "\n"

    from_addr = profile.smtp_from or account_email or (profile.emails[0] if profile.emails else "")
    return Rendered(to_addr=to_addr, from_addr=from_addr, subject=SUBJECT, body=body)


def _wrap(paragraph: str) -> str:
    out = []
    for line in paragraph.split("\n"):
        if line.startswith(("- ", "1.", "2.", "3.")) or len(line) <= 76:
            out.append(line)
        else:
            out.append(textwrap.fill(line, 76))
    return "\n".join(out)


def to_message(r: Rendered, unsent: bool = True) -> EmailMessage:
    msg = EmailMessage()
    if r.from_addr:
        msg["From"] = r.from_addr
    if r.to_addr:
        msg["To"] = r.to_addr
    msg["Subject"] = r.subject
    msg["Date"] = formatdate(localtime=True)
    domain = r.from_addr.rsplit("@", 1)[-1] if "@" in r.from_addr else "footprint.local"
    msg["Message-ID"] = make_msgid(domain=domain)
    if unsent:
        msg["X-Unsent"] = "1"  # Outlook / some clients open this as an editable draft
    msg.set_content(r.body)
    return msg


def mailto_link(r: Rendered) -> str:
    return f"mailto:{quote(r.to_addr)}?subject={quote(r.subject)}&body={quote(r.body)}"


# -------------------------------------------------------------- drafts table


def eligible_items(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Open account items whose service has no self-serve delete button."""
    rows = conn.execute(
        """SELECT i.* FROM items i LEFT JOIN services s ON s.id = i.service_id
           WHERE i.kind='account' AND i.status='found'
             AND (s.id IS NULL OR s.jdm_email IS NOT NULL AND s.jdm_email != ''
                  OR s.jdm_difficulty IS NULL OR s.jdm_difficulty NOT IN ('easy','medium'))
             AND NOT EXISTS (SELECT 1 FROM drafts d WHERE d.item_id=i.id AND d.status IN ('draft','approved','sent'))
           ORDER BY i.priority, i.title"""
    ).fetchall()
    return rows


def create_draft(
    conn: sqlite3.Connection, item_id: int, template: str = "auto", to_addr: str | None = None,
    account_email: str | None = None, username: str | None = None,
) -> int:
    item = tracker.get_item(conn, item_id)
    if item is None:
        raise KeyError(f"No item {item_id}")
    service = conn.execute("SELECT * FROM services WHERE id=?", (item["service_id"],)).fetchone() \
        if item["service_id"] else None
    if to_addr is None:
        to_addr = (service["jdm_email"] if service and service["jdm_email"] else "")
    if account_email is None:
        addrs = loads(service["addresses"], []) if service else []
        account_email = addrs[0] if addrs else ""
    if username is None:
        users = [u for u in (loads(service["pm_usernames"], []) if service else []) if "@" not in u]
        username = users[0] if users else ""
    cur = conn.execute(
        """INSERT INTO drafts(item_id, template, to_addr, account_email, username, created_at)
           VALUES (?,?,?,?,?,?)""",
        (item_id, template, to_addr.strip(), account_email.strip(), username.strip(), tracker.now_iso()),
    )
    tracker.log_event(conn, item_id, item["status"], item["status"], "deletion request drafted")
    conn.commit()
    return cur.lastrowid


def update_draft(conn: sqlite3.Connection, draft_id: int, **fields) -> None:
    allowed = {"to_addr", "account_email", "username", "template", "status"}
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"Cannot change {bad}")
    if "template" in fields and fields["template"] not in TEMPLATES:
        raise ValueError("Unknown template")
    row = get_draft(conn, draft_id)
    if row is None or row["status"] not in ("draft",) and set(fields) != {"status"}:
        raise ValueError("Only unsent drafts can be edited")
    sets = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE drafts SET {sets} WHERE id=?", (*[str(v).strip() for v in fields.values()], draft_id))
    conn.commit()


def get_draft(conn: sqlite3.Connection, draft_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT d.*, i.title AS service_name, i.domain AS domain, i.status AS item_status
           FROM drafts d JOIN items i ON i.id = d.item_id WHERE d.id=?""",
        (draft_id,),
    ).fetchone()


def list_drafts(conn: sqlite3.Connection, status: str | None = None) -> list[sqlite3.Row]:
    sql = """SELECT d.*, i.title AS service_name, i.domain AS domain FROM drafts d
             JOIN items i ON i.id = d.item_id"""
    params: tuple = ()
    if status:
        sql += " WHERE d.status=?"
        params = (status,)
    return conn.execute(sql + " ORDER BY d.id", params).fetchall()


def render_draft(draft: sqlite3.Row, profile: Profile) -> Rendered:
    return render(draft["template"], profile, draft["service_name"], draft["account_email"],
                  draft["username"], draft["to_addr"])


def drafts_dir() -> Path:
    d = paths.home() / "drafts"
    d.mkdir(exist_ok=True)
    paths.restrict_permissions(d, directory=True)
    return d


def write_eml(draft: sqlite3.Row, profile: Profile, out_dir: Path | None = None) -> Path:
    out_dir = Path(out_dir) if out_dir else drafts_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-." else "-" for c in (draft["domain"] or str(draft["item_id"])))
    path = out_dir / f"delete-request-{draft['id']}-{safe}.eml"
    path.write_bytes(bytes(to_message(render_draft(draft, profile))))
    paths.restrict_permissions(path)
    return path


def open_in_mail_app(path: Path) -> None:
    """Open an .eml with the system's default handler (your mail app). Local only."""
    if sys.platform.startswith("win"):
        os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=False)  # noqa: S603,S607
    else:
        subprocess.run(["xdg-open", str(path)], check=False)  # noqa: S603,S607
