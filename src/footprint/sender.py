"""Send approved deletion requests through SMTP (normally Proton Mail Bridge).

Nothing is ever sent automatically. The only way out is:

1. you approve a specific batch of drafts (a button in the UI, or typing
   SEND at the ``footprint send`` prompt), which is recorded in ``batches``;
2. that batch is sent right away, in the same action.

A rolling 24-hour cap (``daily_send_cap``, default 10) is enforced both when a
batch is approved and again before every single message.
"""

from __future__ import annotations

import ipaddress
import smtplib
import sqlite3
import ssl
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from . import drafting, tracker
from .db import get_setting
from .profile import Profile


class SendError(RuntimeError):
    pass


def sent_last_24h(conn: sqlite3.Connection) -> int:
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
    return conn.execute("SELECT COUNT(*) FROM drafts WHERE status='sent' AND sent_at >= ?", (since,)).fetchone()[0]


def remaining_today(conn: sqlite3.Connection) -> int:
    return max(0, int(get_setting(conn, "daily_send_cap")) - sent_last_24h(conn))


def approve_batch(conn: sqlite3.Connection, draft_ids: list[int], approved_by: str) -> int:
    """Record your approval of exactly these drafts. Returns the batch id."""
    ids = sorted(set(int(i) for i in draft_ids))
    if not ids:
        raise SendError("No drafts selected.")
    rows = [drafting.get_draft(conn, i) for i in ids]
    for i, row in zip(ids, rows):
        if row is None:
            raise SendError(f"Draft {i} does not exist.")
        if row["status"] != "draft":
            raise SendError(f"Draft {i} is {row['status']}, not a draft.")
        if "@" not in (row["to_addr"] or ""):
            raise SendError(f"Draft {i} ({row['service_name']}) has no recipient address yet.")
    left = remaining_today(conn)
    if len(ids) > left:
        raise SendError(f"That is {len(ids)} emails but only {left} more may be sent in the next 24 hours "
                        f"(daily_send_cap). Approve fewer.")
    cur = conn.execute(
        "INSERT INTO batches(approved_at, approved_by, size) VALUES (?,?,?)",
        (tracker.now_iso(), approved_by, len(ids)),
    )
    batch_id = cur.lastrowid
    conn.executemany("UPDATE drafts SET status='approved', batch_id=? WHERE id=?", [(batch_id, i) for i in ids])
    conn.commit()
    return batch_id


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def tls_context(host: str, cafile: str) -> ssl.SSLContext:
    if cafile:
        return ssl.create_default_context(cafile=cafile)
    if _is_loopback(host):
        # Proton Mail Bridge uses a self-signed certificate. The connection never
        # leaves this machine, so skip verification unless you give smtp_cafile.
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return ssl.create_default_context()


SmtpFactory = Callable[[str, int, str, ssl.SSLContext], smtplib.SMTP]


def default_smtp(host: str, port: int, security: str, ctx: ssl.SSLContext) -> smtplib.SMTP:
    if security == "ssl":
        return smtplib.SMTP_SSL(host, port, context=ctx, timeout=60)
    smtp = smtplib.SMTP(host, port, timeout=60)
    smtp.starttls(context=ctx)
    return smtp


@dataclass
class SendResult:
    sent: list[int] = field(default_factory=list)
    failed: dict[int, str] = field(default_factory=dict)


def send_batch(
    conn: sqlite3.Connection, batch_id: int, profile: Profile, smtp_factory: SmtpFactory | None = None
) -> SendResult:
    smtp_factory = smtp_factory or default_smtp
    if not (profile.smtp_username and profile.smtp_password and profile.smtp_from):
        raise SendError("Set smtp_from, smtp_username and smtp_password in your profile "
                        "(footprint profile edit). For Proton, use the Bridge credentials.")
    rows = conn.execute(
        "SELECT id FROM drafts WHERE batch_id=? AND status='approved' ORDER BY id", (batch_id,)
    ).fetchall()
    if not rows:
        raise SendError(f"Batch {batch_id} has nothing approved to send.")
    host = get_setting(conn, "smtp_host")
    port = int(get_setting(conn, "smtp_port"))
    security = get_setting(conn, "smtp_security")
    ctx = tls_context(host, get_setting(conn, "smtp_cafile"))
    result = SendResult()

    def unapprove() -> None:
        conn.execute("UPDATE drafts SET status='draft', batch_id=NULL WHERE batch_id=? AND status='approved'",
                     (batch_id,))
        conn.commit()

    try:
        smtp = smtp_factory(host, port, security, ctx)
    except (OSError, smtplib.SMTPException) as exc:
        unapprove()
        raise SendError(f"Could not connect to {host}:{port} ({exc}). Is Proton Mail Bridge running?") from exc
    try:
        try:
            smtp.login(profile.smtp_username, profile.smtp_password)
        except (OSError, smtplib.SMTPException) as exc:
            unapprove()
            raise SendError(f"SMTP login failed ({exc}). Check the Bridge username/password in your profile.") from exc
        for r in rows:
            draft = drafting.get_draft(conn, r["id"])
            if remaining_today(conn) <= 0:
                result.failed[draft["id"]] = "daily cap reached"
                conn.execute("UPDATE drafts SET status='draft', batch_id=NULL WHERE id=?", (draft["id"],))
                continue
            rendered = drafting.render_draft(draft, profile)
            rendered.from_addr = profile.smtp_from
            msg = drafting.to_message(rendered, unsent=False)
            try:
                smtp.send_message(msg)
            except smtplib.SMTPException as exc:
                conn.execute("UPDATE drafts SET status='failed', error=? WHERE id=?", (str(exc)[:500], draft["id"]))
                result.failed[draft["id"]] = str(exc)
                conn.commit()
                continue
            conn.execute(
                "UPDATE drafts SET status='sent', sent_at=?, message_id=?, error=NULL WHERE id=?",
                (tracker.now_iso(), msg["Message-ID"], draft["id"]),
            )
            tracker.set_status(conn, draft["item_id"], "requested",
                               note=f"deletion request emailed to {rendered.to_addr} (batch {batch_id})")
            result.sent.append(draft["id"])
            conn.commit()
    finally:
        try:
            smtp.quit()
        except (smtplib.SMTPException, OSError):
            pass
    conn.commit()
    return result
