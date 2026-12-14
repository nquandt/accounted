"""Streaming readers for mail exports.

Only message *headers* are read. Bodies are skipped line by line and are never
held in memory beyond a single line, never parsed and never stored, so multi-GB
MBOX files are processed in constant memory.

Supported inputs:
  * MBOX files (Google Takeout, Thunderbird, Proton Mail Bridge exports, ...)
  * .eml files (Proton Mail Export Tool writes one per message)
  * directories containing any of the above (searched recursively)
  * .zip archives containing any of the above (e.g. a Google Takeout zip)
"""

from __future__ import annotations

import email.utils
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.parser import BytesHeaderParser
from email import policy
from pathlib import Path
from typing import BinaryIO, Iterator

# Stop collecting header bytes after this much; anything bigger is malformed.
MAX_HEADER_BYTES = 256 * 1024

_FROM_LINE = re.compile(rb"^From \S*\s.*\d")
_HEADER_PARSER = BytesHeaderParser(policy=policy.compat32)


@dataclass
class MessageHeaders:
    source: str
    message_id: str | None = None
    from_addr: str = ""
    from_name: str = ""
    to_addrs: list[str] = field(default_factory=list)
    delivered_to: list[str] = field(default_factory=list)
    subject: str = ""
    date: datetime | None = None
    has_list_unsubscribe: bool = False
    bulk: bool = False


# ---------------------------------------------------------------- iteration


def iter_inputs(paths: list[Path]) -> Iterator[MessageHeaders]:
    """Yield the headers of every message found in the given paths."""
    for path in paths:
        path = Path(path)
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_file() and _kind(child.name):
                    yield from _iter_file(child)
        elif path.is_file():
            yield from _iter_file(path)
        else:
            raise FileNotFoundError(f"No such file or directory: {path}")


def _kind(name: str) -> str | None:
    lower = name.lower()
    if lower.endswith(".eml"):
        return "eml"
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith((".mbox", ".mbx")) or "." not in Path(lower).name:
        # Thunderbird stores mailboxes as extension-less files ("Inbox").
        return "mbox"
    return None


def _iter_file(path: Path) -> Iterator[MessageHeaders]:
    kind = _kind(path.name) or "mbox"
    if kind == "zip":
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                member_kind = _kind(info.filename)
                if member_kind not in ("mbox", "eml"):
                    continue
                label = f"{path.name}!{info.filename}"
                with zf.open(info) as fh:
                    if member_kind == "eml":
                        yield from _iter_eml_stream(fh, label)
                    else:
                        yield from iter_mbox_stream(fh, label)
    elif kind == "eml":
        with open(path, "rb") as fh:
            yield from _iter_eml_stream(fh, path.name)
    else:
        with open(path, "rb") as fh:
            if not _looks_like_mbox(fh):
                return
            yield from iter_mbox_stream(fh, path.name)


def _looks_like_mbox(fh: BinaryIO) -> bool:
    start = fh.read(5)
    fh.seek(0)
    return start == b"From "


def _is_blank(line: bytes) -> bool:
    return line in (b"\n", b"\r\n", b"\r")


def iter_mbox_stream(fh: BinaryIO, label: str) -> Iterator[MessageHeaders]:
    """Split an MBOX stream into messages and yield their parsed headers.

    A message starts at a ``From `` line that is the first line of the file or
    follows a blank line. Bodies are skipped without being kept.
    """
    header_buf: list[bytes] | None = None  # collecting headers when not None
    header_size = 0
    prev_blank = True
    for line in fh:
        if prev_blank and line.startswith(b"From ") and _FROM_LINE.match(line):
            if header_buf is not None:
                # The previous message had no body separator; still parse it.
                yield _parse(b"".join(header_buf), label)
            header_buf = []
            header_size = 0
            prev_blank = False
            continue
        blank = _is_blank(line)
        if header_buf is not None:
            if blank or header_size > MAX_HEADER_BYTES:
                yield _parse(b"".join(header_buf), label)
                header_buf = None
            else:
                header_buf.append(line)
                header_size += len(line)
        prev_blank = blank
    if header_buf is not None:
        yield _parse(b"".join(header_buf), label)


def _iter_eml_stream(fh: BinaryIO, label: str) -> Iterator[MessageHeaders]:
    buf: list[bytes] = []
    size = 0
    for line in fh:
        if _is_blank(line) or size > MAX_HEADER_BYTES:
            break
        buf.append(line)
        size += len(line)
    if buf:
        yield _parse(b"".join(buf), label)


# ------------------------------------------------------------------ parsing


def decode_text(value: object) -> str:
    """Decode an RFC 2047 header value to a clean single-line string."""
    if value is None:
        return ""
    raw = str(value)
    try:
        text = str(make_header(decode_header(raw)))
    except Exception:
        text = raw
    return " ".join(text.split())


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    # Reject obviously bogus dates (spam often has them).
    if dt.year < 1990 or dt > datetime.now(timezone.utc) + timedelta(days=366):
        return None
    return dt


def _parse(raw: bytes, label: str) -> MessageHeaders:
    msg = _HEADER_PARSER.parsebytes(raw, headersonly=True)
    headers = MessageHeaders(source=label)

    mid = msg.get("Message-ID") or msg.get("Message-Id")
    if mid:
        headers.message_id = str(mid).strip() or None

    name, addr = email.utils.parseaddr(decode_text(msg.get("From")))
    headers.from_name = name.strip().strip('"')
    headers.from_addr = addr.strip().lower()

    recipients: list[str] = []
    for hdr in ("Delivered-To", "X-Original-To", "To", "Cc"):
        values = [decode_text(v) for v in msg.get_all(hdr, [])]
        for _, a in email.utils.getaddresses(values):
            a = a.strip().lower()
            if "@" in a and a not in recipients:
                recipients.append(a)
    headers.to_addrs = recipients
    for hdr in ("Delivered-To", "X-Original-To"):
        for _, a in email.utils.getaddresses([decode_text(v) for v in msg.get_all(hdr, [])]):
            a = a.strip().lower()
            if "@" in a and a not in headers.delivered_to:
                headers.delivered_to.append(a)

    headers.subject = decode_text(msg.get("Subject"))[:300]
    headers.date = parse_date(msg.get("Date"))
    headers.has_list_unsubscribe = msg.get("List-Unsubscribe") is not None
    precedence = str(msg.get("Precedence", "")).lower()
    auto = str(msg.get("Auto-Submitted", "")).lower()
    headers.bulk = (
        headers.has_list_unsubscribe
        or precedence in ("bulk", "list", "junk")
        or (auto not in ("", "no"))
        or msg.get("List-Id") is not None
    )
    return headers
