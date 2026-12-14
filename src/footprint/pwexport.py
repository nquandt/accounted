"""Read password-manager / browser CSV exports.

Only the site URL, the login name and a creation time (if present) are kept.
Passwords, notes, TOTP secrets and every other column are dropped as soon as
each row is read and are never stored or logged.

Column names are auto-detected, which covers Proton Pass, Bitwarden,
1Password, KeePassXC, Chrome/Edge/Brave, Firefox and Safari exports.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .domains import registrable

URL_COLUMNS = ("url", "urls", "login_uri", "website", "uri", "web site", "address", "origin_url")
USER_COLUMNS = ("username", "login_username", "email", "user", "login", "user name", "login name")
CREATED_COLUMNS = ("createtime", "timecreated", "created", "created_at", "creationtime")

_SPLIT = re.compile(r"[\s,;|\[\]\"']+")


@dataclass
class PasswordEntry:
    domain: str
    username: str
    created: datetime | None
    source: str


def _find(header: list[str], names: tuple[str, ...]) -> int | None:
    lowered = [h.strip().lower() for h in header]
    for name in names:
        if name in lowered:
            return lowered.index(name)
    return None


def _parse_time(value: str) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        num = float(value)
        if num > 1e11:  # milliseconds
            num /= 1000
        if num <= 0:
            return None
        return datetime.fromtimestamp(num, tz=timezone.utc)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _domains_in(cell: str) -> list[str]:
    found = []
    for token in _SPLIT.split(cell or ""):
        if "." not in token or token.startswith(("android://", "androidapp://", "ios://")):
            continue
        reg = registrable(token)
        if reg and reg not in found:
            found.append(reg)
    return found


def iter_password_csv(path: Path) -> Iterator[PasswordEntry]:
    """Yield one entry per (row, domain). Raises ValueError if no URL column."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        try:
            header = next(reader)
        except StopIteration:
            return
        url_i = _find(header, URL_COLUMNS)
        if url_i is None:
            raise ValueError(f"{Path(path).name}: no URL column found (looked for {', '.join(URL_COLUMNS)})")
        user_i = _find(header, USER_COLUMNS)
        created_i = _find(header, CREATED_COLUMNS)
        for row in reader:
            if url_i >= len(row):
                continue
            username = row[user_i].strip() if user_i is not None and user_i < len(row) else ""
            created = _parse_time(row[created_i]) if created_i is not None and created_i < len(row) else None
            for domain in _domains_in(row[url_i]):
                yield PasswordEntry(domain=domain, username=username[:200], created=created, source=Path(path).name)
            del row  # drop passwords and notes immediately
