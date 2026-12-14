"""Optional Have I Been Pwned lookup (https://haveibeenpwned.com/API/v3).

Off by default. Runs only when you pass ``--hibp`` *and* set the
``HIBP_API_KEY`` environment variable. It sends each of your email addresses
to HIBP, one request per address, and nothing else.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

API = "https://haveibeenpwned.com/api/v3/breachedaccount/{account}?truncateResponse=false"
ENV_KEY = "HIBP_API_KEY"


@dataclass
class Breach:
    name: str
    title: str
    domain: str
    breach_date: str
    data_classes: list[str]
    account: str


class HibpError(RuntimeError):
    pass


Fetcher = Callable[[str, dict[str, str]], tuple[int, bytes]]


def _urllib_fetch(url: str, headers: dict[str, str]) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 (fixed https URL)
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read() if exc.fp else b""


def api_key() -> str | None:
    key = os.environ.get(ENV_KEY, "").strip()
    return key or None


def lookup(
    accounts: list[str],
    key: str,
    fetch: Fetcher = _urllib_fetch,
    delay: float = 6.5,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Breach]:
    """Return every breach for the given accounts. ``delay`` respects the rate limit."""
    headers = {"hibp-api-key": key, "User-Agent": "footprint-local-privacy-tool"}
    breaches: list[Breach] = []
    for i, account in enumerate(accounts):
        if i:
            sleep(delay)
        url = API.format(account=urllib.parse.quote(account, safe=""))
        for attempt in range(4):
            status, body = fetch(url, headers)
            if status == 429:
                sleep(delay * (attempt + 1))
                continue
            break
        if status == 404:
            continue
        if status == 401:
            raise HibpError("HIBP rejected the API key (401)")
        if status != 200:
            raise HibpError(f"HIBP returned HTTP {status}")
        for item in json.loads(body.decode("utf-8")):
            breaches.append(
                Breach(
                    name=str(item.get("Name", "")),
                    title=str(item.get("Title") or item.get("Name", "")),
                    domain=str(item.get("Domain") or "").lower(),
                    breach_date=str(item.get("BreachDate") or ""),
                    data_classes=[str(x) for x in item.get("DataClasses") or []],
                    account=account,
                )
            )
    return breaches
