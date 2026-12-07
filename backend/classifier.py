"""Urgency classification for request triage.

Port of the color rules used on the board (red / yellow / green / gray),
with manual_overrides taking precedence over anything an automated sync computes.

Dates and idle time use America/Los_Angeles business days. Weekends and US federal
holidays are not business days. A manual status inside manual_overrides always wins.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")

STATUS_RED = "red"
STATUS_YELLOW = "yellow"
STATUS_GREEN = "green"
STATUS_GRAY = "gray"
VALID_STATUS = {STATUS_RED, STATUS_YELLOW, STATUS_GREEN, STATUS_GRAY}

CLOSED_STAGES = {"Delivered/Closed", "Delivered", "Closed"}
LOST_STAGES = {"Lost"}


def today_pt() -> date:
    return datetime.now(PT).date()


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    shift = (weekday - first.weekday()) % 7
    return first + timedelta(days=shift + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        cursor = date(year, 12, 31)
    else:
        cursor = date(year, month + 1, 1) - timedelta(days=1)
    while cursor.weekday() != weekday:
        cursor -= timedelta(days=1)
    return cursor


def _observe(day: date) -> date:
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


def federal_holidays(year: int) -> set[date]:
    """US federal holidays, with weekend dates observed on the adjacent weekday."""
    fixed = [
        date(year, 1, 1),
        date(year, 6, 19),
        date(year, 7, 4),
        date(year, 11, 11),
        date(year, 12, 25),
    ]
    floating = [
        _nth_weekday(year, 1, 0, 3),  # MLK
        _nth_weekday(year, 2, 0, 3),  # Presidents
        _last_weekday(year, 5, 0),  # Memorial
        _nth_weekday(year, 9, 0, 1),  # Labor
        _nth_weekday(year, 10, 0, 2),  # Columbus / Indigenous Peoples
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving
    ]
    return {_observe(day) for day in fixed} | set(floating)


_HOLIDAY_CACHE: dict[int, set[date]] = {}


def holidays_for(year: int) -> set[date]:
    cached = _HOLIDAY_CACHE.get(year)
    if cached is None:
        cached = federal_holidays(year)
        _HOLIDAY_CACHE[year] = cached
    return cached


def is_business_day(day: date) -> bool:
    """Weekdays only, matching color.py. Holidays are still business days there."""
    return day.weekday() < 5


def business_days_between(start: date, end: date) -> int:
    """Business days strictly after `start`, through `end` inclusive.

    Same-day activity is 0. A Friday activity measured on Monday is 1.
    """
    if end <= start:
        return 0
    count = 0
    cursor = start + timedelta(days=1)
    while cursor <= end:
        if is_business_day(cursor):
            count += 1
        cursor += timedelta(days=1)
    return count


def parse_date(value: object) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.astimezone(PT).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        if "T" in text or text.endswith("Z") or "+" in text[10:]:
            return parse_datetime(text).date()
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def parse_datetime(value: object) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.astimezone(PT) if value.tzinfo else value.replace(tzinfo=PT)
    text = str(value).strip().replace("Z", "+00:00")
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.combine(date.fromisoformat(text[:10]), datetime.min.time())
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=PT)
    return parsed.astimezone(PT)


def short_date(day: date) -> str:
    return f"{day.month}/{day.day}"


def idle_business_days(last_activity: object, today: date | None = None) -> int | None:
    moment = parse_datetime(last_activity)
    if moment is None:
        parsed = parse_date(last_activity)
        if parsed is None:
            return None
        moment_date = parsed
    else:
        moment_date = moment.date()
    return business_days_between(moment_date, today or today_pt())


def _overrides(job: dict) -> dict:
    raw = job.get("manual_overrides") or {}
    if isinstance(raw, str):
        import json

        try:
            raw = json.loads(raw) or {}
        except json.JSONDecodeError:
            raw = {}
    return raw if isinstance(raw, dict) else {}


def _flags(job: dict) -> dict:
    raw = job.get("flags") or {}
    if isinstance(raw, str):
        import json

        try:
            raw = json.loads(raw) or {}
        except json.JSONDecodeError:
            raw = {}
    return raw if isinstance(raw, dict) else {}


def flag_names(job: dict) -> set[str]:
    """Accept the real list-of-strings flags and the dict form used in the app."""
    raw = job.get("flags") or []
    if isinstance(raw, str):
        import json

        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = []
    if isinstance(raw, dict):
        return {str(key) for key, value in raw.items() if value}
    if isinstance(raw, list):
        return {str(item) for item in raw if item}
    return set()


def _status_override(overrides: dict) -> tuple[str, str] | None:
    manual = overrides.get("status")
    if isinstance(manual, dict):
        value = str(manual.get("value") or "").lower()
        if value in VALID_STATUS:
            return value, str(manual.get("reason") or "Set by the operator")
        return None
    if isinstance(manual, str) and manual.lower() in VALID_STATUS:
        reason = overrides.get("status_reason") or "Set by the operator"
        return manual.lower(), str(reason)
    return None


def classify(job: dict, today: date | None = None) -> tuple[str, str]:
    """Return (status, status_reason) using the same order as color.py.

    First match wins. manual_overrides.status beats the rules. Delivered/Closed
    is green. Lost is gray. Due today and an unsent draft are red. Business-day
    windows count weekdays only, the same way color.py does.
    """
    today = today or today_pt()
    overridden = _status_override(_overrides(job))
    if overridden:
        return overridden

    stage = (job.get("stage") or "").strip()
    flags = flag_names(job)
    need = str(job.get("need_date") or "")[:10]
    as_of = today.isoformat()
    owner = job.get("owner") or ""
    stalled = bool(job.get("stalled"))
    idle = job.get("idle_business_days")
    if idle is None and job.get("last_activity"):
        idle = idle_business_days(job.get("last_activity"), today)
    idle_value = int(idle or 0)
    refs = [str(item) for item in (job.get("refs") or [])]
    has_po = any(item.startswith("PO") for item in refs)

    if stage == "Lost":
        return STATUS_GRAY, "Lost: customer passed"
    if stage in CLOSED_STAGES:
        return STATUS_GREEN, "Delivered or closed"
    if need and need < as_of:
        return STATUS_RED, f"Need date {int(need[5:7])}/{int(need[8:10])} has passed"
    if need == as_of:
        return STATUS_RED, "Due today"
    if "draft_blocking" in flags:
        return STATUS_RED, "Your reply is sitting unsent in Outlook Drafts"
    if "customer_chasing_no_reply" in flags:
        return STATUS_RED, "Customer is chasing and no reply was found"
    if "ack_required" in flags or "ack_due" in flags:
        return STATUS_RED, "Order acknowledgement/confirmation required"
    if owner in {"Outside sales", "Inside sales"} and stalled:
        return STATUS_RED, f"Waiting on you, idle {idle_value} business days"
    if need and business_days_between(today, date.fromisoformat(need)) <= 1 and not has_po:
        return STATUS_RED, "Needed tomorrow; no quote or PO yet"
    if need and business_days_between(today, date.fromisoformat(need)) <= 5:
        return STATUS_YELLOW, f"Need date {int(need[5:7])}/{int(need[8:10])} within 5 business days"
    if stalled:
        return STATUS_YELLOW, f"Stalled: idle {idle_value} business days"
    if "acks_unverified" in flags:
        return STATUS_YELLOW, "Order acks not seen for every PO"
    if owner == "Outside sales":
        return STATUS_YELLOW, "Next step is yours"
    if stage in {"In fulfillment", "Order/PO"}:
        if idle_value >= 5:
            return STATUS_YELLOW, f"No update in {idle_value} business days"
        if owner in {"Vendor", "Supplier"} and not need:
            return STATUS_YELLOW, "Waiting on supplier"
        return STATUS_GREEN, "On schedule" if need else "Moving; recent activity"
    if stage == "Quoted" and idle_value <= 4:
        return STATUS_GREEN, "Quoted, recent activity"
    if owner in {"Vendor", "Supplier"}:
        return STATUS_YELLOW, "Waiting on supplier"
    if owner == "Customer":
        return STATUS_YELLOW, "Waiting on customer"
    return STATUS_YELLOW, "Waiting on others"
