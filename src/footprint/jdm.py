"""JustDeleteMe dataset (https://github.com/jdm-contrib/jdm, MIT licence).

A copy of ``_data/sites.json`` is vendored in ``footprint/data``. ``footprint
update-jdm`` downloads a fresh copy into the footprint data directory, which
then takes precedence over the vendored one.
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from pathlib import Path

from . import paths
from .domains import registrable

JDM_URL = "https://raw.githubusercontent.com/jdm-contrib/jdm/master/_data/sites.json"
DIFFICULTIES = ("easy", "medium", "hard", "limited", "impossible")


@dataclass(frozen=True)
class JdmEntry:
    name: str
    url: str
    difficulty: str
    notes: str
    email: str
    domains: tuple[str, ...]


def _parse(data: object) -> list[JdmEntry]:
    if not isinstance(data, list):
        raise ValueError("JustDeleteMe data must be a JSON list")
    entries = []
    for item in data:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        domains = item.get("domains") or []
        if not isinstance(domains, list):
            domains = []
        entries.append(
            JdmEntry(
                name=str(item["name"]),
                url=str(item.get("url") or ""),
                difficulty=str(item.get("difficulty") or "").lower(),
                notes=str(item.get("notes") or ""),
                email=str(item.get("email") or ""),
                domains=tuple(str(d).lower() for d in domains if d),
            )
        )
    return entries


def load_entries(path: Path | None = None) -> list[JdmEntry]:
    if path is None:
        override = paths.jdm_override_path()
        if override.exists():
            path = override
    if path is not None:
        return _parse(json.loads(Path(path).read_text(encoding="utf-8")))
    raw = resources.files("footprint").joinpath("data/jdm_sites.json").read_text(encoding="utf-8")
    return _parse(json.loads(raw))


class JdmIndex:
    """Lookup of JustDeleteMe entries by registrable domain."""

    def __init__(self, entries: list[JdmEntry]):
        self.entries = entries
        self._by_domain: dict[str, JdmEntry] = {}
        for entry in entries:
            candidates = list(entry.domains)
            if entry.url:
                candidates.append(entry.url)
            for cand in candidates:
                reg = registrable(cand)
                if not reg:
                    continue
                # Prefer the entry that lists the domain explicitly, then the first seen.
                existing = self._by_domain.get(reg)
                if existing is None or (reg not in existing.domains and reg in entry.domains):
                    self._by_domain[reg] = entry

    def lookup(self, domain: str | None) -> JdmEntry | None:
        if not domain:
            return None
        return self._by_domain.get(domain)

    def __len__(self) -> int:
        return len(self.entries)


@lru_cache(maxsize=1)
def default_index() -> JdmIndex:
    return JdmIndex(load_entries())


def refresh(url: str = JDM_URL, timeout: float = 60.0) -> tuple[Path, int]:
    """Download the latest sites.json into the data directory. Network call."""
    req = urllib.request.Request(url, headers={"User-Agent": "footprint-jdm-refresh"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (fixed https URL)
        body = resp.read()
    data = json.loads(body.decode("utf-8"))
    entries = _parse(data)
    if len(entries) < 500:
        raise ValueError(f"Refusing suspiciously small JustDeleteMe file ({len(entries)} entries)")
    dest = paths.jdm_override_path()
    tmp = dest.with_suffix(".tmp")
    tmp.write_bytes(body)
    tmp.replace(dest)
    default_index.cache_clear()
    return dest, len(entries)
