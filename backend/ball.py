"""Who has the next step, and what inside sales should do.

Classification is deterministic and does not mention mail drafts.
"""

from __future__ import annotations

import json
import re

COURTS = ("inside_sales", "outside_sales", "vendor", "customer", "done")
ACTION_TYPES = ("send_rfqs", "build_quote", "chase_vendor", "enter_order", "none")

_BUILD_CUES = (
    "mark up",
    "build quote",
    "write quote",
    "vendor quote",
    "quotes in",
    "pricing in",
    "quote received",
    "ready to quote",
    "send the customer quote",
)
_CHASE_CUES = (
    "chas",
    "follow up with",
    "supplier",
    "vendor",
    "get pricing",
    "pricing from",
    "lead time",
    "tracking",
    "expedit",
)
_RFQ_TOKEN = re.compile(
    r"\bR0\d{5,}\b|\bRFQ[\s#-]*[A-Z0-9-]{4,}\b|\b\d{6,9}\b",
    re.IGNORECASE,
)
_DRAFT_NOISE = re.compile(
    r"(?:\b(?:in|as an|as a|as)\s+)?outlook drafts?(?:\s*\([^)]*\))?",
    re.IGNORECASE,
)


_COMMERCIAL_NUMBER = re.compile(
    r"\b(?:P\.?O\.?|QT|QUOTE|Q|S\.?O\.?|SOQU)\s*[#:]?\s*[A-Z0-9\-]{3,}",
    re.IGNORECASE,
)


def solicitation_ids(*parts: object) -> set[str]:
    """Distinct RFQ / solicitation numbers found in text or attachment names.

    Purchase orders, quote numbers, and sales orders are not solicitations.
    A bare 6–9 digit token counts only after those labels are removed, so
    "PO 4204004" does not look like a second RFQ.
    """
    blob = " ".join(str(part or "") for part in parts)
    labeled = _COMMERCIAL_NUMBER.sub(" ", blob)
    found: set[str] = set()
    for match in _RFQ_TOKEN.findall(labeled):
        token = re.sub(r"^(?:rfq)[\s#-]*", "", match, flags=re.IGNORECASE).strip("-# ").upper()
        while token.upper().startswith("RFQ"):
            token = re.sub(r"^(?:RFQ)[\s#-]*", "", token, flags=re.IGNORECASE).strip("-# ").upper()
        digits = re.sub(r"\D", "", token)
        if re.fullmatch(r"R0\d{5,}", token, flags=re.IGNORECASE):
            found.add(token.upper())
        elif len(digits) >= 6:
            found.add(digits)
        elif len(token) >= 4 and not token.isdigit():
            found.add(token.upper())
    return found


def _text(job: dict, events: list[dict] | None) -> str:
    bits = [
        job.get("next_action") or "",
        job.get("ask") or "",
        " ".join(job.get("refs") or []),
    ]
    for event in events or []:
        bits.append(event.get("body") or "")
        bits.append(event.get("subject") or "")
        bits.append(event.get("snippet") or "")
    return " ".join(bits)


def scrub_outlook_drafts(text: str) -> str:
    """Remove private draft-status wording without eating the rest of the sentence."""
    cleaned = _DRAFT_NOISE.sub("", text or "")
    cleaned = re.sub(r"\s+([;,.)])", r"\1", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -—,.;")
    return cleaned


def _clean(text: str, fallback: str) -> str:
    return scrub_outlook_drafts(text or "") or fallback


def _flags(job: dict) -> set[str]:
    raw = job.get("flags") or []
    if isinstance(raw, dict):
        return {str(key) for key, value in raw.items() if value}
    if isinstance(raw, list):
        return {str(item) for item in raw if item}
    return set()


def _pricing_ready(blob: str) -> bool:
    """Vendor pricing is in hand, not merely the name of a supplier we might RFQ."""
    if any(cue in blob for cue in _BUILD_CUES):
        return True
    if re.search(r"build the (?:customer )?quote|quotes? (?:arrived|received)", blob):
        return True
    if re.search(r"(?<!for )(?<!request for )\bquote in\b", blob):
        return True
    return False


def _handed_to_outside_sales(events: list[dict] | None) -> bool:
    for event in events or []:
        blob = f"{event.get('subject') or ''} {event.get('body') or ''}".casefold()
        if "handed to outside sales" in blob or "built quote handed" in blob:
            return True
    return False


def classify_ball_in_court(job: dict, events: list[dict] | None = None) -> tuple[str, str, str]:
    """Return (ball_in_court, inside_action_type, inside_action)."""
    stage = (job.get("stage") or "").strip()
    if stage in {"Delivered/Closed", "Lost"}:
        return "done", "none", ""

    flags = _flags(job)
    next_action = job.get("next_action") or ""
    ask = (job.get("ask") or "").strip()
    customer = job.get("customer") or ""
    blob = _text(job, events).casefold()
    next_cf = next_action.casefold()

    if stage == "Order/PO":
        asks_entry = bool(re.search(r"\b(enter|process|place)\b.{0,40}\border", next_cf))
        ack_words = ("acknowledg", "portal", "promise date")
        if any(word in blob for word in ack_words) and not asks_entry:
            return "outside_sales", "none", ""
        needs_entry = (
            not (job.get("so_number") or "").strip()
            or asks_entry
            or job.get("status") in {"red", "yellow"}
        )
        if needs_entry:
            po = job.get("po_number") or "the customer PO"
            instruction = _clean(next_action, f"Enter the order in the ERP for PO {po} — {ask}")
            return "inside_sales", "enter_order", instruction
        return "vendor", "none", ""

    if stage == "In fulfillment":
        if job.get("status") == "red" or any(word in next_cf for word in ("chas", "vendor", "supplier", "tracking", "expedit")):
            return "inside_sales", "chase_vendor", _clean(next_action, f"Follow up with the supplier on {ask}")
        if re.search(r"\b(outside sales|outside|rep)\b", next_cf) and any(word in next_cf for word in ("deliver", "pod", "call")):
            return "outside_sales", "none", ""
        return "vendor", "none", ""

    if stage == "New / Intake":
        if re.search(r"\b(outside sales|outside|rep)\b", next_cf) and re.search(r"visit|call|decide", next_cf):
            return "outside_sales", "none", ""
        sourcing = any(word in next_cf for word in ("rfq", "vendor", "supplier", "sourcing"))
        if "draft" in next_cf and not sourcing:
            return "outside_sales", "none", ""
        return "inside_sales", "send_rfqs", _clean(next_action, f"Send supplier RFQs for {ask}")

    if stage == "RFQ Out":
        if _handed_to_outside_sales(events):
            return "outside_sales", "none", ""
        if _pricing_ready(blob):
            refs = [str(ref) for ref in (job.get("refs") or [])][:3]
            ref_text = ", ".join(refs)
            fallback = f"Build the customer quote in the ERP{f' from {ref_text}' if ref_text else ''}."
            instruction = _clean(next_action, fallback)
            missing = [ref for ref in refs if ref.casefold() not in instruction.casefold()]
            if missing:
                instruction = f"{instruction} Vendor quote refs: {', '.join(missing)}."
            return "inside_sales", "build_quote", instruction
        chase_language = bool(
            re.search(r"chas|follow up|get pricing|pricing from|expedit", next_cf)
        )
        chasing = (
            int(job.get("idle_business_days") or 0) >= 2
            or bool(job.get("stalled"))
            or "customer_chasing_no_reply" in flags
            or chase_language
        )
        if chasing:
            return "inside_sales", "chase_vendor", _clean(next_action, f"Chase the supplier for pricing on {ask}")
        vendor_cue = any(cue in blob for cue in _BUILD_CUES + ("rfq", "vendor", "supplier", "sourcing", "chas"))
        if job.get("has_draft") or "draft_blocking" in flags:
            if not vendor_cue:
                return "outside_sales", "none", ""
        if int(job.get("idle_business_days") or 0) < 2:
            return "vendor", "none", ""
        return "vendor", "none", ""

    if stage == "Quoted":
        if "customer_chasing_no_reply" in flags or "draft_blocking" in flags or job.get("has_draft") or job.get("status") == "red":
            return "outside_sales", "none", ""
        return "customer", "none", ""

    return "outside_sales", "none", ""


def backfill_ball(conn) -> int:
    """Fill ball-in-court on rows that have never been classified and are not locked."""
    updated = 0
    rows = conn.execute(
        """
        SELECT * FROM jobs
        WHERE (ball_in_court IS NULL OR ball_in_court = '')
          AND COALESCE(ball_in_court_locked, 0) = 0
        """
    ).fetchall()
    for row in rows:
        flags = json.loads(row["flags_json"] or "{}")
        refs = json.loads(row["refs_json"] or "[]")
        job = dict(row)
        job["flags"] = flags
        job["refs"] = refs
        job["stalled"] = bool(row["stalled"])
        court, action_type, action = classify_ball_in_court(job)
        conn.execute(
            """
            UPDATE jobs
            SET ball_in_court = ?, inside_action_type = ?, inside_action = ?
            WHERE id = ?
            """,
            (court, action_type, action, row["id"]),
        )
        updated += 1
    return updated


def inside_sales_counts(jobs: list[dict]) -> dict:
    def count(pred) -> int:
        return sum(1 for job in jobs if pred(job))

    return {
        "send_rfqs": count(lambda job: job.get("ball_in_court") == "inside_sales" and job.get("inside_action_type") == "send_rfqs"),
        "build_quote": count(lambda job: job.get("ball_in_court") == "inside_sales" and job.get("inside_action_type") == "build_quote"),
        "chase_vendor": count(lambda job: job.get("ball_in_court") == "inside_sales" and job.get("inside_action_type") == "chase_vendor"),
        "enter_order": count(lambda job: job.get("ball_in_court") == "inside_sales" and job.get("inside_action_type") == "enter_order"),
        "total_inside_sales": count(lambda job: job.get("ball_in_court") == "inside_sales"),
        "waiting_outside_sales": count(lambda job: job.get("ball_in_court") == "outside_sales"),
        "waiting_vendor": count(lambda job: job.get("ball_in_court") == "vendor"),
        "waiting_customer": count(lambda job: job.get("ball_in_court") == "customer"),
        "done": count(lambda job: job.get("ball_in_court") == "done"),
    }
