"""Registrable-domain helpers.

tldextract is configured to use only the Public Suffix List snapshot bundled
with the package: it never fetches anything over the network.
"""

from __future__ import annotations

from functools import lru_cache
from urllib.parse import urlsplit

import tldextract

_EXTRACT = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)

# Consumer mailbox providers. Mail *from* an address at these domains is from a
# person, not a service you signed up for, so it is ignored as a signal.
FREEMAIL = frozenset(
    {
        "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "rocketmail.com",
        "hotmail.com", "outlook.com", "live.com", "msn.com", "aol.com", "icloud.com",
        "me.com", "mac.com", "proton.me", "protonmail.com", "protonmail.ch", "pm.me",
        "gmx.com", "gmx.net", "gmx.de", "web.de", "mail.com", "yandex.com", "yandex.ru",
        "zoho.com", "fastmail.com", "tutanota.com", "tuta.io", "hey.com", "comcast.net",
        "verizon.net", "att.net", "sbcglobal.net", "mail.ru", "qq.com", "163.com",
    }
)

# Services that send mail from a different registrable domain than their site.
SENDER_ALIASES = {
    "facebookmail.com": "facebook.com",
    "redditmail.com": "reddit.com",
    "dropboxmail.com": "dropbox.com",
    "makenotion.com": "notion.so",
    "lyftmail.com": "lyft.com",
    "twitter.com": "x.com",
    "nflxext.com": "netflix.com",
}


def service_domain(addr: str) -> str | None:
    """Registrable domain of a sender, mapped through SENDER_ALIASES."""
    reg = registrable(addr)
    return SENDER_ALIASES.get(reg, reg) if reg else None


@lru_cache(maxsize=65536)
def registrable(host_or_addr: str) -> str | None:
    """Return the registrable domain (e.g. ``mail.example.co.uk`` -> ``example.co.uk``).

    Accepts a hostname, an email address or a URL.
    """
    value = (host_or_addr or "").strip().lower()
    if not value:
        return None
    if "://" in value:
        value = urlsplit(value).hostname or ""
    elif "@" in value:
        value = value.rsplit("@", 1)[1]
    value = value.strip(".").split(":")[0].split("/")[0]
    if not value:
        return None
    ext = _EXTRACT(value)
    if not ext.domain or not ext.suffix:
        return None
    return f"{ext.domain}.{ext.suffix}"


def is_freemail(domain: str | None) -> bool:
    return bool(domain) and domain in FREEMAIL
