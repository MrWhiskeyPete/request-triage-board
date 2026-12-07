"""Classify Outlook messages and decide when a job should move stage.

Nothing here transmits mail. Inbox mail from a the company teammate to an outside
recipient is treated as company outbound (outside sales was copied). Mail that stays
inside example.com does not count as a customer reply.
"""

from __future__ import annotations

import re

PRE_QUOTE_STAGES = {"New / Intake", "RFQ Out", "Waiting on Supplier", "Needs Quote"}

_EMAIL_RE = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.IGNORECASE)
_QUOTE_NUMBER_RE = re.compile(
    r"\bQT\s*#?\s*\d{3,}|\bQuote\s*#\s*\d{3,}|\bQ-\d{3,}",
    re.IGNORECASE,
)
_SUBJECT_PREFIX_RE = re.compile(r"^(?:(?:re|fw|fwd)\s*:\s*)+", re.IGNORECASE)
_SUPPLIER_RFQ_RE = re.compile(
    r"reseller pricing|best reseller|\brfq\b|availability and lead time|request for quote",
    re.IGNORECASE,
)
_CUSTOMER_QUOTE_PHRASE_RE = re.compile(
    r"please find (?:our|the) quote|attached (?:is )?(?:our|the) quote|our quotation|quote attached",
    re.IGNORECASE,
)


def internal_domains(settings) -> set[str]:
    raw = getattr(settings, "internal_domains", None) or ("example.com",)
    return {item.strip().lower() for item in raw if item and item.strip()}


def email_addresses(*parts: object) -> list[str]:
    found: list[str] = []
    for part in parts:
        if not part:
            continue
        for match in _EMAIL_RE.findall(str(part)):
            lowered = match.lower()
            if lowered not in found:
                found.append(lowered)
    return found


def _domain(address: str) -> str:
    if "@" not in address:
        return ""
    return address.rsplit("@", 1)[1].lower()


def is_internal_address(address: str, domains: set[str]) -> bool:
    domain = _domain(address)
    return bool(domain) and domain in domains


def normalize_subject(subject: str | None) -> str:
    text = _SUBJECT_PREFIX_RE.sub("", subject or "").strip()
    return re.sub(r"\s+", " ", text).casefold()


def subjects_match(left: str | None, right: str | None) -> bool:
    a = normalize_subject(left)
    b = normalize_subject(right)
    if len(a) < 8 or len(b) < 8:
        return False
    return a == b or a in b or b in a


def classify_outlook_event(message: dict, domains: set[str]) -> str:
    """Return email_draft, email_out, email_in, or email_internal."""
    folder = (message.get("folder") or "inbox").lower()
    if folder in {"draft", "drafts"}:
        return "email_draft"
    if folder in {"sent", "sentitems", "sent items"}:
        return "email_out"
    sender = (message.get("sender_address") or message.get("sender_email") or "").strip()
    sender_emails = email_addresses(sender) or ([sender.lower()] if "@" in sender else [])
    sender_internal = any(is_internal_address(item, domains) for item in sender_emails)
    if not sender_internal:
        return "email_in"
    recipients = email_addresses(
        message.get("recipients"),
        message.get("to"),
        message.get("to_recipients"),
        message.get("cc"),
        message.get("cc_recipients"),
    )
    external = [item for item in recipients if not is_internal_address(item, domains)]
    if external:
        return "email_out"
    return "email_internal"


def _attachment_names(message: dict) -> str:
    names = []
    for item in message.get("attachments") or []:
        if isinstance(item, str):
            names.append(item)
        elif isinstance(item, dict):
            names.append(str(item.get("name") or item.get("filename") or ""))
    return " ".join(names)


def looks_like_supplier_rfq(message: dict) -> bool:
    blob = f"{message.get('subject') or ''}\n{message.get('body') or ''}"
    return bool(_SUPPLIER_RFQ_RE.search(blob))


def looks_like_customer_quote(message: dict) -> bool:
    if looks_like_supplier_rfq(message):
        return False
    blob = f"{message.get('subject') or ''}\n{message.get('body') or ''}"
    if _QUOTE_NUMBER_RE.search(blob):
        return True
    if _CUSTOMER_QUOTE_PHRASE_RE.search(blob):
        return True
    names = _attachment_names(message)
    if re.search(r"quote", names, re.IGNORECASE) and re.search(r"\.pdf\b", names, re.IGNORECASE):
        return True
    return False


def quote_sent_note(message: dict) -> str:
    folder = (message.get("folder") or "").lower()
    sender = (message.get("sender") or message.get("sender_name") or "A the company teammate").strip()
    if folder in {"sent", "sentitems", "sent items"}:
        return "Stage → Quoted. Quote sent by outside sales from mail."
    return f"Stage → Quoted. Quote sent by {sender}, with outside sales copied."


def supplier_rfq_note(message: dict) -> str:
    folder = (message.get("folder") or "").lower()
    sender = (message.get("sender") or message.get("sender_name") or "Outside sales").strip()
    if folder in {"sent", "sentitems", "sent items"}:
        return "Stage → RFQ Out. Supplier RFQ sent by outside sales from mail."
    return f"Stage → RFQ Out. Supplier RFQ sent by {sender}, with outside sales copied."
