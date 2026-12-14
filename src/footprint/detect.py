"""Classify a message's headers into account-related signals.

Only the subject, sender and a few list headers are looked at; bodies never.
Patterns are deliberately conservative and mostly English, with a few common
variants in other languages. Add your own in ``EXTRA_PATTERNS`` if needed.
"""

from __future__ import annotations

import re

# Ordered from most to least telling. A message gets every category it matches.
SIGNUP = "signup"            # welcome / verify / confirm / activate
RESET = "password_reset"     # reset / change password
SECURITY = "security"        # new sign-in, verification codes, 2FA
RECEIPT = "receipt"          # orders, invoices, payments, subscriptions
TERMS = "terms_update"       # "we're updating our terms/privacy policy"
DELETED = "deletion"         # "your account has been deleted/closed"
NEWSLETTER = "newsletter"    # bulk mail with List-Unsubscribe / Precedence: bulk

ACCOUNT_CATEGORIES = (SIGNUP, RESET, SECURITY, RECEIPT, TERMS)

_PATTERNS: dict[str, list[str]] = {
    SIGNUP: [
        r"\bwelcome\b", r"\bverify (your )?([\w.-]+ )?(e-?mail|account|address)",
        r"\bconfirm (your )?([\w.-]+ )?(e-?mail|account|registration|sign ?up|subscription|address)",
        r"\bactivate (your )?([\w.-]+ )?account", r"\baccount (activation|created|confirmation)",
        r"\bthanks? (you )?for (signing up|registering|joining|creating)",
        r"\b(complete|finish) (your )?(registration|sign ?up)", r"\byour new .{0,20}account",
        r"\bemail (address )?verification", r"\bwillkommen\b", r"\bbienvenid[oa]s?\b",
        r"\bbienvenue\b", r"\bbenvenut[oa]\b", r"\bbestätige",
    ],
    RESET: [
        r"\bpassword (reset|change|changed|recovery|assistance|update)",
        r"\breset (your )?password", r"\bforgot (your )?password", r"\bnew password",
        r"\bpasswor[dt] (zurücksetzen|geändert)", r"\brestablecer (tu |su )?contraseña",
        r"\bréinitialis",
    ],
    SECURITY: [
        r"\bnew (sign[- ]?in|login|device)", r"\b(sign[- ]?in|login) (attempt|alert|from|detected)",
        r"\bsecurity (alert|code|notice|notification)", r"\bverification code",
        r"\bone[- ]time (pass)?code", r"\b(two|2)[- ]?(factor|step)", r"\b2fa\b",
        r"\byour (login|sign[- ]in|security) code", r"\bsuspicious (activity|sign)",
        r"\bunusual (activity|sign)",
    ],
    RECEIPT: [
        r"\breceipt\b", r"\binvoice\b", r"\border (confirm|#|no\.?|number|placed|received|shipped)",
        r"\byour order\b", r"\byour .{0,30}\bpurchase\b", r"\bpayment (received|confirm|successful|failed|declined|method)",
        r"\b(purchase|subscription) (confirm|receipt|renew)", r"\bsubscription\b.{0,30}\b(renew|expir|cancel|activ)",
        r"\bbilling\b", r"\byou(’|')?ve been charged", r"\bthank(s| you) for (your )?(purchase|order|payment)",
        r"\brefund\b", r"\bfree trial\b", r"\bpaypal\b", r"\brechnung\b", r"\bfactura\b", r"\bfacture\b",
    ],
    TERMS: [
        r"\b(updat\w*|changes? to) (to )?(our )?(terms|privacy (policy|notice)|user agreement)",
        r"\b(terms of (service|use)|privacy policy) (update|change)",
    ],
    DELETED: [
        r"\baccount (has been |was )?(deleted|closed|deactivated|removed|terminated)",
        r"\b(deletion|closure) (of your account|request|confirm)", r"\baccount (deletion|closure)",
        r"\bwe(’|')?re sorry to see you go\b"
    ],
}

EXTRA_PATTERNS: dict[str, list[str]] = {}

_COMPILED = {
    cat: re.compile("|".join(f"(?:{p})" for p in pats + EXTRA_PATTERNS.get(cat, [])), re.IGNORECASE)
    for cat, pats in _PATTERNS.items()
}

_NOREPLY = re.compile(
    r"^(no-?reply|do-?not-?reply|donotreply|notifications?|notify|info|news|newsletter|"
    r"hello|hi|team|support|help|account(s)?|billing|receipts?|orders?|security|"
    r"service|updates?|mailer|marketing|welcome|verify|auth)([-_.+].*)?@",
    re.IGNORECASE,
)


def classify(subject: str, bulk: bool) -> set[str]:
    """Return the set of categories a message falls into."""
    cats = {cat for cat, rx in _COMPILED.items() if subject and rx.search(subject)}
    if bulk and not cats:
        cats.add(NEWSLETTER)
    return cats


def looks_automated(from_addr: str) -> bool:
    """True if the sender address looks like a service mailbox (noreply@, info@, ...)."""
    return bool(_NOREPLY.match(from_addr or ""))
