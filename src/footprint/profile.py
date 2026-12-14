"""Encrypted personal profile.

Your name, postal addresses, date of birth, email addresses and state are kept
in ``profile.enc``, encrypted with AES-256-GCM under a key derived from your
passphrase with scrypt. The plaintext only ever exists in memory. There is no
recovery: forget the passphrase and you re-create the profile.

The passphrase is asked for interactively, or read from FOOTPRINT_PASSPHRASE
(convenient for scripts, but it then sits in your shell environment).
"""

from __future__ import annotations

import base64
import getpass
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from . import paths

FORMAT = "footprint-profile-v1"
AAD = FORMAT.encode()
SCRYPT_N = 2**17
SCRYPT_R = 8
SCRYPT_P = 1
ENV_PASSPHRASE = "FOOTPRINT_PASSPHRASE"


@dataclass
class Profile:
    full_name: str = ""
    other_names: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    postal_addresses: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    date_of_birth: str = ""
    country: str = "US"
    state: str = ""  # two-letter US state code; picks the deletion-request template
    # Sending (Module 3). Proton Mail Bridge shows these under the account's
    # "Mailbox details"; the Bridge password is not your Proton password.
    smtp_from: str = ""
    smtp_username: str = ""
    smtp_password: str = ""

    SECRET_FIELDS = ("smtp_password",)

    @classmethod
    def from_dict(cls, data: dict) -> "Profile":
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)


class ProfileError(RuntimeError):
    pass


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(data: str) -> bytes:
    return base64.b64decode(data.encode("ascii"))


def _derive(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(passphrase.encode("utf-8"))


def encrypt(profile: Profile, passphrase: str, n: int = SCRYPT_N) -> dict:
    if not passphrase:
        raise ProfileError("An empty passphrase is not allowed")
    salt = os.urandom(16)
    nonce = os.urandom(12)
    key = _derive(passphrase, salt, n, SCRYPT_R, SCRYPT_P)
    plaintext = json.dumps(asdict(profile)).encode("utf-8")
    ct = AESGCM(key).encrypt(nonce, plaintext, AAD)
    return {
        "format": FORMAT,
        "kdf": {"name": "scrypt", "n": n, "r": SCRYPT_R, "p": SCRYPT_P, "salt": _b64(salt)},
        "cipher": {"name": "AES-256-GCM", "nonce": _b64(nonce)},
        "ciphertext": _b64(ct),
    }


def decrypt(blob: dict, passphrase: str) -> Profile:
    if blob.get("format") != FORMAT:
        raise ProfileError("Unknown profile file format")
    kdf = blob["kdf"]
    key = _derive(passphrase, _unb64(kdf["salt"]), int(kdf["n"]), int(kdf["r"]), int(kdf["p"]))
    try:
        plaintext = AESGCM(key).decrypt(_unb64(blob["cipher"]["nonce"]), _unb64(blob["ciphertext"]), AAD)
    except InvalidTag:
        raise ProfileError("Wrong passphrase, or the profile file is damaged") from None
    return Profile.from_dict(json.loads(plaintext.decode("utf-8")))


def save(profile: Profile, passphrase: str, path: Path | None = None) -> Path:
    path = Path(path) if path else paths.profile_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(encrypt(profile, passphrase), indent=2), encoding="utf-8")
    paths.restrict_permissions(tmp)
    tmp.replace(path)
    return path


def load(passphrase: str, path: Path | None = None) -> Profile:
    path = Path(path) if path else paths.profile_path()
    if not path.exists():
        raise ProfileError(f"No profile yet. Create one with: footprint profile init")
    return decrypt(json.loads(path.read_text(encoding="utf-8")), passphrase)


def exists(path: Path | None = None) -> bool:
    return (Path(path) if path else paths.profile_path()).exists()


def ask_passphrase(confirm: bool = False) -> str:
    env = os.environ.get(ENV_PASSPHRASE)
    if env:
        return env
    first = getpass.getpass("Profile passphrase: ")
    if confirm:
        if len(first) < 10:
            raise ProfileError("Use a passphrase of at least 10 characters")
        if getpass.getpass("Repeat passphrase: ") != first:
            raise ProfileError("Passphrases do not match")
    return first
