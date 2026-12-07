"""Pull quote, PO, and sales-order numbers out of free text. Never invent amounts."""

from __future__ import annotations

import re

# Explicit currency only. Bare part numbers and PO digits are not dollars.
_MONEY_RE = re.compile(
    r"\$\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.(\d{2}))?"
)
_PO_RE = re.compile(
    r"\bP\.?O\.?\s*(?:#|No\.?|Number)?\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/]{2,})",
    re.IGNORECASE,
)
_QT_LABELED_RE = re.compile(
    r"\b(?:QT|QUOTE)\s*(?:#|No\.?)?\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/]{2,})",
    re.IGNORECASE,
)
_QT_BARE_RE = re.compile(r"\bQ(\d{5,})\b")
_SO_RE = re.compile(
    r"\bS\.?O\.?\s*(?:#|No\.?)?\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/]{2,})",
    re.IGNORECASE,
)
_WORD_BEFORE_PO = re.compile(r"(needed|pending|request|requested)\b", re.IGNORECASE)


def parse_money(value: object) -> float | None:
    """Parse an explicit numeric amount or a $ string. Anything else is null."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    if text.lower() in {"none", "null", "n/a", "na", "—", "-"}:
        return None
    match = _MONEY_RE.search(text)
    if match and text.lstrip().startswith("$"):
        return _amount(match)
    cleaned = text.replace(",", "").replace("$", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def money_from_text(text: str) -> float | None:
    """Use a dollar amount only when the text states exactly one.

    Several different $ figures (a unit price and a total, for example) are left
    null so the board does not guess which number was meant.
    """
    if not text:
        return None
    found: list[float] = []
    for match in _MONEY_RE.finditer(text):
        amount = _amount(match)
        if amount not in found:
            found.append(amount)
    if len(found) == 1:
        return found[0]
    return None


def _amount(match: re.Match[str]) -> float:
    dollars = match.group(1).replace(",", "")
    cents = match.group(2)
    if cents:
        return float(f"{dollars}.{cents}")
    return float(dollars)


def _first(pattern: re.Pattern[str], text: str, group: int = 1) -> str | None:
    match = pattern.search(text)
    if not match:
        return None
    for index in range(group, match.lastindex + 1 if match.lastindex else group):
        value = match.group(index)
        if value:
            return value.strip()
    return None


def extract_identifiers(*parts: object) -> dict[str, str | None]:
    text = "\n".join(str(part) for part in parts if part)
    po = None
    for match in _PO_RE.finditer(text):
        token = match.group(1).strip()
        window = text[max(0, match.start() - 12) : match.start()].lower()
        if _WORD_BEFORE_PO.search(window) and not any(ch.isdigit() for ch in token):
            continue
        if not any(ch.isdigit() for ch in token):
            continue
        po = token
        break
    quote = _first(_QT_LABELED_RE, text)
    if quote is None:
        bare = _QT_BARE_RE.search(text)
        quote = f"Q{bare.group(1)}" if bare else None
    so_match = _SO_RE.search(text)
    so = None
    if so_match:
        if so_match.group(1):
            digits = so_match.group(1)
            so = digits
        else:
            so = so_match.group(2)
    return {"po_number": po, "quote_number": quote, "so_number": so}


def resolve_est_value(raw: dict, text: str) -> float | None:
    """Prefer an explicit field. Otherwise a single $ amount in the job text."""
    for key in ("est_value", "value", "amount", "estimate", "est"):
        if key in raw and raw.get(key) not in (None, ""):
            return parse_money(raw.get(key))
    return money_from_text(text)
