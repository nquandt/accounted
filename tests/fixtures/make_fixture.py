"""Generate the synthetic test mailbox and password exports.

Everything here is invented. The person ("Alex Example") and their addresses
use the reserved example.com / example.org domains. Service domains are real
so the JustDeleteMe enrichment has something to match, but no message was
ever sent by those services.

Run:  python tests/fixtures/make_fixture.py
"""

from __future__ import annotations

import base64
import json
from email.header import Header
from email.utils import format_datetime
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).parent
ME_OLD = "alex.example@example.com"     # the "old Gmail-style" address
ME_NEW = "alex@example.org"             # the "new Proton-style" address


def d(y, m, day, h=12):
    return datetime(y, m, day, h, 0, tzinfo=timezone.utc)


# (date, from, to, subject, extra headers)
MESSAGES: list[tuple] = []


def add(date, sender, to, subject, *, bulk=False, mid=None, extra=None, body="Synthetic message body.\n"):
    headers = extra or {}
    if bulk:
        headers.setdefault("List-Unsubscribe", "<mailto:unsubscribe@invalid.example>")
    MESSAGES.append((date, sender, to, subject, headers, mid, body))


# Dropbox: signed up 2012, dormant since 2015.
add(d(2012, 3, 4), "Dropbox <no-reply@dropbox.com>", ME_OLD, "Welcome to Dropbox!")
add(d(2012, 3, 4, 13), "Dropbox <no-reply@dropbox.com>", ME_OLD, "Please verify your email address")
add(d(2014, 7, 1), "Dropbox <no-reply@dropboxmail.com>", ME_OLD, "Reset your Dropbox password")
add(d(2015, 1, 9), "Dropbox <no-reply@dropbox.com>", ME_OLD, "Your Dropbox is almost full", bulk=True)

# MySpace: ancient account (and in a known breach in the HIBP mock).
add(d(2007, 5, 20), "MySpace <noreply@myspace.com>", ME_OLD, "Confirm your MySpace account")
add(d(2008, 2, 2), "MySpace <noreply@myspace.com>", ME_OLD, "You have 3 new friend requests", bulk=True)

# LinkedIn: active, security mail, also in the password manager.
add(d(2010, 9, 9), "LinkedIn <security-noreply@linkedin.com>", ME_OLD, "Please confirm your email address")
add(d(2019, 4, 4), "LinkedIn <security-noreply@linkedin.com>", ME_OLD, "New sign-in to your LinkedIn account")
add(d(2026, 11, 2), "LinkedIn <messages-noreply@linkedin.com>", ME_NEW, "Updates to our User Agreement")

# Spotify: monthly receipts, switched address in 2023.
add(d(2016, 2, 1), "Spotify <no-reply@spotify.com>", ME_OLD, "Welcome to Spotify Premium")
for year in range(2016, 2027):
    to = ME_OLD if year < 2023 else ME_NEW
    add(d(year, 6, 1), "Spotify <no-reply@spotify.com>", to, f"Your Spotify Premium receipt")

# Adobe: one purchase in 2013.
add(d(2013, 10, 3), "Adobe <mail@mail.adobe.com>", ME_OLD, "Your Adobe order confirmation")

# Etsy: two orders.
add(d(2019, 11, 25), "Etsy Transactions <transaction@etsy.com>", ME_OLD, "Your Etsy Purchase from CraftShop (1234567)")
add(d(2021, 12, 2), "Etsy Transactions <transaction@etsy.com>", ME_OLD, "Thanks for your order!")

# Evernote: signed up, later deleted.
add(d(2011, 1, 15), "Evernote <team@evernote.com>", ME_OLD, "Welcome to Evernote")
add(d(2020, 8, 30), "Evernote <team@evernote.com>", ME_OLD, "Your Evernote account has been closed")

# Reddit sends from redditmail.com.
add(d(2017, 3, 3), "Reddit <noreply@redditmail.com>", ME_OLD, "Verify your Reddit email address")
add(d(2022, 3, 3), "Reddit <noreply@redditmail.com>", ME_OLD, "Reddit password reset")

# Duolingo: RFC 2047-encoded subject with emoji.
add(d(2021, 1, 2), "Duo <hello@duolingo.com>", ME_NEW,
    Header("Welcome to Duolingo! 🦉", "utf-8").encode())

# A small unknown service not in JustDeleteMe.
add(d(2018, 4, 4), "Tiny Recipe App <hello@tinyrecipe-example-app.com>", ME_OLD, "Thanks for signing up for Tiny Recipe App")

# Newsletter only (Medium digest), nothing account-like.
add(d(2024, 5, 5), "Medium Daily Digest <noreply@medium.com>", ME_NEW, "The best stories this week", bulk=True)
add(d(2025, 5, 5), "Medium Daily Digest <noreply@medium.com>", ME_NEW, "Stories you might like", bulk=True)

# Personal mail: a friend at a freemail provider and a colleague. Must be ignored.
add(d(2015, 6, 6), "Sam Friend <sam.friend@gmail.com>", ME_OLD, "Welcome back from your trip!")
add(d(2016, 6, 6), "Jordan Colleague <jordan@acmecorp-example.com>", ME_OLD, "Lunch on Friday?")

# Mail you sent yourself (From: you). Must be ignored.
add(d(2016, 7, 7), f"Alex Example <{ME_OLD}>", "sam.friend@gmail.com", "Re: Welcome back from your trip!")

# The same Dropbox welcome again (duplicate Message-ID from an overlapping export).
MESSAGES.append(MESSAGES[0])

# Body with an escaped >From line and an unescaped "From the team" line.
add(d(2020, 2, 2), "Notion Team <team@makenotion.com>", ME_NEW, "Welcome to Notion",
    body="Hi!\n\n>From now on you can...\n\nFrom the team\n")

# Large fake attachment: the parser must skip it without storing it.
big = base64.encodebytes(b"x" * 300_000).decode()
add(d(2018, 9, 9), "Canva <invoice@canva.com>", ME_OLD, "Your Canva Pro invoice",
    body="--b\nContent-Type: application/pdf\n\n" + big + "--b--\n")

# Missing/garbage Date header: kept, just undated.
add(None, "Strava <no-reply@strava.com>", ME_OLD, "Confirm your Strava account",
    extra={"Date": "not a real date"})


def render_message(i: int, msg: tuple) -> str:
    date, sender, to, subject, headers, mid, body = msg
    lines = [f"From {sender.split('<')[-1].rstrip('>')} {(date or d(2000,1,1)).strftime('%a %b %d %H:%M:%S %Y')}"]
    lines.append(f"Message-ID: <{mid or f'synthetic-{i}'}@footprint.invalid>")
    lines.append(f"From: {sender}")
    lines.append(f"To: {to}")
    if to in (ME_OLD, ME_NEW):
        lines.append(f"Delivered-To: {to}")
    lines.append(f"Subject: {subject}")
    if "Date" not in headers:
        lines.append(f"Date: {format_datetime(date)}")
    for k, v in headers.items():
        lines.append(f"{k}: {v}")
    lines.append("MIME-Version: 1.0")
    lines.append("Content-Type: text/plain; charset=utf-8")
    return "\n".join(lines) + "\n\n" + body + "\n"


def build_mbox() -> str:
    parts = []
    for i, msg in enumerate(MESSAGES):
        parts.append(render_message(i, msg))
    return "".join(parts)


PROTON_PASS_CSV = """type,name,url,email,username,password,note,totp,createTime,modifyTime,vault
login,LinkedIn,https://www.linkedin.com/login,alex.example@example.com,,hunter2-FAKE,,,1284000000,1600000000,Personal
login,GitHub,https://github.com/login,alex@example.org,alex-example,FAKE-pass-1,,,1500000000,1500000000,Personal
login,Dropbox,"https://www.dropbox.com, https://dropbox.com",alex.example@example.com,,FAKE-pass-2,,,1330000000,1330000000,Personal
note,Wifi,,,,,"not a login",,1500000000,1500000000,Personal
"""

CHROME_CSV = """name,url,username,password,note
forum.example-oldboard.net,https://forum.example-oldboard.net/login,alexx,FAKE-pass-3,
"""


def _broker(bid, name, site, stage, sent, resp=None, rtype=None, confirm=None, form=None, req_status="sent",
            past=False):
    b = {
        "broker_id": bid, "broker_name": name, "broker_email": f"privacy@{site}", "broker_website": f"https://www.{site}",
        "pipeline_status": stage, "past_deadline": past,
        "requests": [{
            "sent_at": sent, "recipient": f"privacy@{site}", "template": "ccpa", "legal_basis": "CCPA",
            "status": req_status, "sent_manually": False,
            "reconstructed_subject": "Request to delete personal information",
            "reconstructed_body": "SECRET-LETTER-BODY Alex Example 1 Example Street",
        }],
        "responses": [],
    }
    if not stage:
        del b["pipeline_status"]
    if resp:
        b["responses"].append({
            "received_at": resp, "type": rtype, "from": f"privacy@{site}", "subject": "Re: your request",
            "confidence": 0.9, "body": "SECRET-REPLY-BODY Dear Alex Example", "needs_review": False,
            **({"confirm_url": confirm} if confirm else {}), **({"form_url": form} if form else {}),
        })
    return b


# Shape of `delistd export --format json` (internal/evidence/evidence.go), invented data.
DELISTD_EXPORT = {
    "generated_at": "2026-12-10T09:00:00Z",
    "profile_id": "default",
    "data_subject": {
        "full_name": "Alex Example", "email": ME_NEW, "date_of_birth": "1990-01-01",
        "phone": "+1 555 0100", "address": "1 Example Street, Exampletown",
    },
    "brokers": [
        _broker("spokeo", "Spokeo", "spokeo.com", "confirmed", "2026-07-01T10:00:00Z",
                "2026-08-01T10:00:00Z", "success"),
        _broker("intelius", "Intelius", "intelius.com", "no_data_held", "2026-11-01T10:00:00Z",
                "2026-12-01T10:00:00Z", "no_data_held"),
        _broker("been-verified", "BeenVerified", "beenverified.com", "awaiting_confirmation",
                "2026-11-20T10:00:00Z", "2026-11-21T10:00:00Z", "confirmation_required",
                confirm="https://www.beenverified.com/confirm/abc123"),
        _broker("whitepages", "Whitepages", "whitepages.com", "form_required", "2026-11-20T10:00:00Z",
                "2026-11-22T10:00:00Z", "form_required", form="https://www.whitepages.com/suppression-requests"),
        _broker("peoplefinders", "PeopleFinders", "peoplefinders.com", "awaiting_captcha", "2026-11-25T10:00:00Z"),
        _broker("radaris", "Radaris", "radaris.com", "email_sent", "2026-12-01T10:00:00Z"),
        _broker("mylife", "MyLife", "mylife.com", "rejected", "2026-09-01T10:00:00Z",
                "2026-09-10T10:00:00Z", "rejected"),
        _broker("oldbroker", "Old Broker", "oldbroker-example.com", "", "2026-10-01T10:00:00Z", req_status="failed"),
        _broker("slowbroker", "Slow Broker", "slowbroker-example.com", "awaiting_response", "2026-09-01T10:00:00Z",
                past=True),
    ],
    "summary": {"total_requests": 9, "sent": 8, "failed": 1, "brokers_contacted": 9, "brokers_responded": 5,
                "past_deadline_no_reply": ["slowbroker"]},
}


def main(out_dir: Path = HERE) -> None:
    mbox = build_mbox()
    # Re-use the same Message-ID for the duplicate (the copy of MESSAGES[0]).
    dup_index = next(i for i, m in enumerate(MESSAGES) if i > 0 and m is MESSAGES[0])
    mbox = mbox.replace(f"<synthetic-{dup_index}@footprint.invalid>", "<synthetic-0@footprint.invalid>")
    (out_dir / "synthetic.mbox").write_text(mbox, encoding="utf-8", newline="\n")
    (out_dir / "proton_pass_export.csv").write_text(PROTON_PASS_CSV, encoding="utf-8", newline="\n")
    (out_dir / "chrome_passwords.csv").write_text(CHROME_CSV, encoding="utf-8", newline="\n")
    (out_dir / "delistd_export.json").write_text(json.dumps(DELISTD_EXPORT, indent=2) + "\n", encoding="utf-8",
                                                 newline="\n")
    print(f"Wrote {len(MESSAGES)} messages")


if __name__ == "__main__":
    main()
