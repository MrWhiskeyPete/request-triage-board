"""Job board operations. Drafts are queued only — this module never sends mail."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from backend.ball import classify_ball_in_court, inside_sales_counts, scrub_outlook_drafts, solicitation_ids
from backend.classifier import (
    PT,
    business_days_between,
    classify,
    idle_business_days,
    parse_date,
    today_pt,
)
from backend.db import Database, dumps, loads
from backend.hermes import append_outbox, build_payload, write_atomic
from backend.outlook_flow import (
    PRE_QUOTE_STAGES,
    classify_outlook_event,
    internal_domains,
    looks_like_customer_quote,
    looks_like_supplier_rfq,
    quote_sent_note,
    subjects_match,
    supplier_rfq_note,
)
from backend.refs import extract_identifiers

STAGES = (
    "New / Intake",
    "Needs Quote",
    "RFQ Out",
    "Waiting on Supplier",
    "Quoted",
    "Order/PO",
    "In fulfillment",
    "Delivered/Closed",
    "Lost",
)
STAGE_COLUMN = {
    "New / Intake": "new",
    "Needs Quote": "new",
    "RFQ Out": "rfq_out",
    "Waiting on Supplier": "rfq_out",
    "Quoted": "quoted",
    "Order/PO": "po_fulfillment",
    "In fulfillment": "po_fulfillment",
    "Delivered/Closed": "closed",
    "Lost": "lost",
}
COLUMN_STAGE = {
    "new": "New / Intake",
    "rfq_out": "RFQ Out",
    "quoted": "Quoted",
    "po_fulfillment": "Order/PO",
    "closed": "Delivered/Closed",
    "lost": "Lost",
}
PRIORITIES = {"P1", "P2", "P3", "P4", "hot"}  # "hot" = the HOT flag on the /flow board
RFQ_STATUSES = {"draft", "sent", "replied", "quoted", "declined", "ooo", "selected"}
BRANCHES = {"Warehouse A", "Warehouse B"}
DRAFT_TYPES = {"customer_reply", "supplier_rfq", "follow_up", "custom"}
OPEN_RFQ = {"draft", "sent", "ooo"}
EDITABLE = {
    "customer",
    "contact",
    "contact_email",
    "contact_phone",
    "channel",
    "ask",
    "stage",
    "kanban_column",
    "owner",
    "need_date",
    "promise_date",
    "est_value",
    "priority",
    "next_action",
    "quote_number",
    "po_number",
    "so_number",
    "tracking_number",
    "line_items",
    "flags",
    "outlook_web_link",
    "outlook_conversation_id",
    "stalled",
    "status",
    "status_reason",
    "last_activity",
    "ball_in_court",
    "inside_action_type",
    "inside_action",
    "ball_in_court_locked",
}
CHASING_HINTS = ("update", "eta", "status", "following up", "any luck", "ship date", "where are")


def now_iso() -> str:
    return datetime.now(PT).isoformat(timespec="seconds")


def column_for(stage: object) -> str:
    if isinstance(stage, dict):
        stage = stage.get("value") or ""
    return STAGE_COLUMN.get(str(stage or ""), "new")


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def _overrides(raw: object) -> dict:
    data = raw if isinstance(raw, dict) else {}
    locked = data.get("locked") or []
    return {
        "locked": list(locked),
        **{key: data[key] for key in ("status", "status_reason") if key in data},
    }


def _lock(overrides: dict, *fields: str) -> dict:
    locked = set(overrides.get("locked") or [])
    locked.update(fields)
    overrides["locked"] = sorted(locked)
    return overrides


def _job_from_row(row) -> dict:
    data = dict(row)
    data["stalled"] = bool(data.get("stalled"))
    data["refs"] = loads(data.pop("refs_json", None), [])
    data["flags"] = loads(data.pop("flags_json", None), {})
    data["manual_overrides"] = _overrides(loads(data.pop("manual_overrides_json", None), {}))
    data["line_items"] = loads(data.pop("line_items_json", None), [])
    if data.get("est_value") is not None:
        data["est_value"] = float(data["est_value"])
    return data


def _next_id(conn) -> str:
    nums = []
    for row in conn.execute("SELECT id FROM jobs"):
        match = re.fullmatch(r"R-(\d+)", row["id"] or "")
        if match:
            nums.append(int(match.group(1)))
    return f"R-{max(nums, default=0) + 1:03d}"


def _insert_event(conn, job_id: str | None, **fields: Any) -> int | None:
    external_id = fields.get("external_id")
    if external_id:
        existing = conn.execute(
            "SELECT id FROM timeline_events WHERE external_id = ?", (external_id,)
        ).fetchone()
        if existing:
            return None
    created = fields.get("created_at") or now_iso()
    cur = conn.execute(
        """
        INSERT INTO timeline_events (
            job_id, event_type, source, external_id, conversation_id, sender,
            sender_address, recipients, subject, body, snippet, event_ts,
            outlook_web_link, attachments_json, matched_confidence, dismissed, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            job_id,
            fields.get("event_type") or "system",
            fields.get("source") or "manual",
            external_id,
            fields.get("conversation_id"),
            fields.get("sender"),
            fields.get("sender_address"),
            fields.get("recipients"),
            fields.get("subject"),
            fields.get("body"),
            fields.get("snippet"),
            fields.get("event_ts") or created,
            fields.get("outlook_web_link"),
            dumps(fields.get("attachments") or []),
            fields.get("matched_confidence"),
            1 if fields.get("dismissed") else 0,
            created,
        ),
    )
    return int(cur.lastrowid)


def _rfq_waiting(rows: list[dict], today) -> bool:
    for row in rows:
        if row.get("status") not in {"sent", "ooo"}:
            continue
        sent = parse_date(row.get("sent_at") or row.get("last_touch_at"))
        if sent and business_days_between(sent, today) >= 3:
            return True
    return False


def _enrich(conn, today=None) -> tuple[list[dict], bool]:
    today = today or today_pt()
    jobs = [_job_from_row(row) for row in conn.execute("SELECT * FROM jobs ORDER BY id")]
    sms_counts: dict[str, int] = {}
    draft_events: dict[str, int] = {}
    for row in conn.execute(
        """
        SELECT job_id, event_type, COUNT(*) AS n
        FROM timeline_events
        WHERE job_id IS NOT NULL AND dismissed = 0
        GROUP BY job_id, event_type
        """
    ):
        if row["event_type"] in {"sms_in", "sms_out"}:
            sms_counts[row["job_id"]] = sms_counts.get(row["job_id"], 0) + row["n"]
        if row["event_type"] == "email_draft":
            draft_events[row["job_id"]] = row["n"]
    pending: dict[str, int] = {}
    for row in conn.execute(
        "SELECT job_id, COUNT(*) AS n FROM draft_queue WHERE status = 'pending' GROUP BY job_id"
    ):
        pending[row["job_id"]] = row["n"]
    rfq_rows: dict[str, list[dict]] = {}
    rfq_counts: dict[str, int] = {}
    rfq_open: dict[str, int] = {}
    for row in conn.execute("SELECT * FROM supplier_rfqs"):
        item = dict(row)
        rfq_rows.setdefault(item["job_id"], []).append(item)
        rfq_counts[item["job_id"]] = rfq_counts.get(item["job_id"], 0) + 1
        if item["status"] in OPEN_RFQ:
            rfq_open[item["job_id"]] = rfq_open.get(item["job_id"], 0) + 1
    note_bits: dict[str, list[str]] = {}
    for row in conn.execute("SELECT job_id, body FROM job_notes"):
        note_bits.setdefault(row["job_id"], []).append(row["body"] or "")
    timeline_bits: dict[str, list[str]] = {}
    for row in conn.execute(
        "SELECT job_id, subject, snippet, body, sender FROM timeline_events WHERE job_id IS NOT NULL"
    ):
        timeline_bits.setdefault(row["job_id"], []).append(
            " ".join(filter(None, [row["subject"], row["snippet"], row["body"], row["sender"]]))
        )
    changed = False
    for job in jobs:
        job_id = job["id"]
        idle = idle_business_days(job.get("last_activity"), today)
        job["idle_business_days"] = idle
        flags = job["flags"] if isinstance(job["flags"], dict) else {}
        job["flags"] = flags
        sms_count = sms_counts.get(job_id, 0)
        pending_count = pending.get(job_id, 0)
        draft_event_count = draft_events.get(job_id, 0)
        job["sms_count"] = sms_count
        job["draft_count"] = pending_count + draft_event_count
        job["rfq_count"] = max(rfq_counts.get(job_id, 0), int(flags.get("rfqs") or 0))
        job["rfq_open_count"] = rfq_open.get(job_id, 0)
        job["has_sms"] = sms_count > 0 or bool(flags.get("sms"))
        job["has_draft"] = bool(
            pending_count or draft_event_count or flags.get("draft_blocking") or flags.get("drafts")
        )
        job["has_unsent_draft"] = job["has_draft"]
        job["supplier_waiting"] = _rfq_waiting(rfq_rows.get(job_id, []), today)
        status, reason = classify(job, today)
        job["status"] = status
        job["status_reason"] = reason
        if not int(job.get("ball_in_court_locked") or 0):
            events = [{"body": bit} for bit in timeline_bits.get(job_id, [])]
            court, action_type, action = classify_ball_in_court(job, events)
            job["ball_in_court"] = court
            job["inside_action_type"] = action_type
            job["inside_action"] = action
        job["needs_me"] = _needs_me(job)
        job["waiting_on_suppliers"] = _waiting(job)
        supplier_names = [row["supplier_name"] for row in rfq_rows.get(job_id, [])]
        job["search_text"] = " ".join(
            filter(
                None,
                [
                    job_id,
                    job.get("customer"),
                    job.get("contact"),
                    job.get("contact_email"),
                    job.get("contact_phone"),
                    job.get("ask"),
                    job.get("quote_number"),
                    job.get("po_number"),
                    job.get("so_number"),
                    job.get("tracking_number"),
                    " ".join(job.get("refs") or []),
                    " ".join(note_bits.get(job_id, [])),
                    " ".join(timeline_bits.get(job_id, [])),
                    " ".join(supplier_names),
                ],
            )
        ).casefold()
        stored_idle = None
        # Persist classification when the stored columns drifted.
        row_status = None
    # second pass uses original rows already copied; compare via a lookup built above
    stored = {
        row["id"]: row
        for row in conn.execute(
            """
            SELECT id, status, status_reason, idle_business_days,
                   ball_in_court, inside_action_type, inside_action
            FROM jobs
            """
        )
    }
    for job in jobs:
        previous = stored.get(job["id"])
        if previous is None:
            continue
        if (
            previous["status"] != job["status"]
            or (previous["status_reason"] or "") != (job["status_reason"] or "")
            or previous["idle_business_days"] != job["idle_business_days"]
            or (previous["ball_in_court"] or "") != (job.get("ball_in_court") or "")
            or (previous["inside_action_type"] or "") != (job.get("inside_action_type") or "")
            or (previous["inside_action"] or "") != (job.get("inside_action") or "")
        ):
            conn.execute(
                """
                UPDATE jobs
                SET status=?, status_reason=?, idle_business_days=?,
                    ball_in_court=?, inside_action_type=?, inside_action=?,
                    updated_at=updated_at
                WHERE id=?
                """,
                (
                    job["status"],
                    job["status_reason"],
                    job["idle_business_days"],
                    job.get("ball_in_court") or "",
                    job.get("inside_action_type") or "none",
                    job.get("inside_action") or "",
                    job["id"],
                ),
            )
            changed = True
    return jobs, changed


def _needs_me(job: dict) -> bool:
    if job.get("kanban_column") in {"closed", "lost"}:
        return False
    flags = job.get("flags") or {}
    if flags.get("your_move") or flags.get("ack_due") or flags.get("asap") or job.get("has_draft"):
        return True
    owner = (job.get("owner") or "Outside sales").strip()
    return owner in {"Outside sales", "Inside sales", "Inside"} and job.get("status") in {"red", "yellow"}


def _waiting(job: dict) -> bool:
    if job.get("kanban_column") in {"closed", "lost"}:
        return False
    if job.get("stage") == "RFQ Out":
        return True
    return bool(job.get("rfq_open_count"))


def _apply_filters(jobs: list[dict], filters: dict) -> list[dict]:
    result = jobs
    if not filters.get("include_closed"):
        result = [job for job in result if job["kanban_column"] not in {"closed", "lost"}]
    if filters.get("status"):
        result = [job for job in result if job["status"] == filters["status"]]
    if filters.get("stage"):
        result = [job for job in result if job["stage"] == filters["stage"]]
    if filters.get("kanban_column"):
        result = [job for job in result if job["kanban_column"] == filters["kanban_column"]]
    if filters.get("owner"):
        wanted = filters["owner"].casefold()
        result = [job for job in result if (job.get("owner") or "").casefold() == wanted]
    if filters.get("customer"):
        wanted = filters["customer"].casefold()
        result = [job for job in result if wanted in (job.get("customer") or "").casefold()]
    if filters.get("has_draft"):
        result = [job for job in result if job["has_draft"]]
    if filters.get("has_sms"):
        result = [job for job in result if job["has_sms"]]
    if filters.get("needs_me"):
        result = [job for job in result if job["needs_me"]]
    if filters.get("waiting_on_suppliers"):
        result = [job for job in result if job["waiting_on_suppliers"]]
    if filters.get("search"):
        needle = filters["search"].casefold().strip()
        result = [job for job in result if needle in job.get("search_text", "")]
    return result


def _public(job: dict) -> dict:
    hidden = {"has_unsent_draft", "supplier_waiting"}
    return {key: value for key, value in job.items() if key not in hidden}


def list_jobs(db: Database, filters: dict | None = None) -> list[dict]:
    filters = filters or {}

    def run(conn):
        jobs, _changed = _enrich(conn)
        return [_public(job) for job in _apply_filters(jobs, filters)]

    return db.write(run)


def _require_job(conn, job_id: str) -> dict:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise ApiError(f"Job {job_id} not found", 404)
    return _job_from_row(row)


def _detail(conn, job_id: str) -> dict:
    jobs, _changed = _enrich(conn)
    job = next((item for item in jobs if item["id"] == job_id), None)
    if job is None:
        raise ApiError(f"Job {job_id} not found", 404)
    rfqs = [dict(row) for row in conn.execute(
        "SELECT * FROM supplier_rfqs WHERE job_id = ? ORDER BY id", (job_id,)
    )]
    for rfq in rfqs:
        if rfq.get("quoted_price") is not None:
            rfq["quoted_price"] = float(rfq["quoted_price"])
    timeline = []
    for row in conn.execute(
        "SELECT * FROM timeline_events WHERE job_id = ? ORDER BY event_ts DESC, id DESC",
        (job_id,),
    ):
        item = dict(row)
        item["attachments"] = loads(item.pop("attachments_json", None), [])
        item["dismissed"] = bool(item.get("dismissed"))
        timeline.append(item)
    notes = [dict(row) for row in conn.execute(
        "SELECT * FROM job_notes WHERE job_id = ? ORDER BY id", (job_id,)
    )]
    drafts = [dict(row) for row in conn.execute(
        "SELECT * FROM draft_queue WHERE job_id = ? ORDER BY id DESC", (job_id,)
    )]
    payload = _public(job)
    payload["supplier_rfqs"] = rfqs
    payload["timeline_events"] = timeline
    payload["notes"] = notes
    payload["draft_queue"] = drafts
    return payload


def get_job(db: Database, job_id: str) -> dict:
    return db.write(lambda conn: _detail(conn, job_id))


def _save_job_columns(conn, job_id: str, fields: dict) -> None:
    if not fields:
        return
    columns = []
    values: list[Any] = []
    for key, value in fields.items():
        columns.append(f"{key} = ?")
        values.append(value)
    values.append(job_id)
    conn.execute(f"UPDATE jobs SET {', '.join(columns)} WHERE id = ?", values)


def _coerce_patch(patch: dict) -> dict:
    unknown = set(patch) - EDITABLE
    if unknown:
        raise ApiError(f"Unknown field: {', '.join(sorted(unknown))}")
    cleaned: dict[str, Any] = {}
    for key, value in patch.items():
        if key in {"need_date", "promise_date", "last_activity"}:
            cleaned[key] = value or None
            if value:
                parsed = parse_date(value) if key != "last_activity" else value
                if key != "last_activity" and parse_date(value) is None:
                    raise ApiError(f"{key} must be a date")
                if key != "last_activity":
                    cleaned[key] = parse_date(value).isoformat()
        elif key == "est_value":
            if value is None or value == "":
                cleaned[key] = None
            else:
                try:
                    cleaned[key] = float(value)
                except (TypeError, ValueError):
                    raise ApiError("est_value must be a number") from None
        elif key == "priority":
            if value in (None, ""):
                cleaned[key] = None
            elif value not in PRIORITIES:
                raise ApiError("priority must be P1, P2, P3, P4, or hot")
            else:
                cleaned[key] = value
        elif key == "stage":
            if value not in STAGES:
                raise ApiError(f"stage must be one of: {', '.join(STAGES)}")
            cleaned[key] = value
        elif key == "kanban_column":
            if value not in COLUMN_STAGE:
                raise ApiError("Unknown kanban column")
            cleaned[key] = value
        elif key == "status":
            if value not in {"red", "yellow", "green", "gray"}:
                raise ApiError("status must be red, yellow, green, or gray")
            cleaned[key] = value
        elif key == "line_items":
            if not isinstance(value, list):
                raise ApiError("line_items must be a list")
            cleaned[key] = value
        elif key == "flags":
            if not isinstance(value, dict):
                raise ApiError("flags must be an object")
            cleaned[key] = value
        elif key == "stalled":
            cleaned[key] = 1 if value else 0
        elif key == "ball_in_court":
            if value not in {"inside_sales", "outside_sales", "vendor", "customer", "done"}:
                raise ApiError("ball_in_court must be inside_sales, outside_sales, vendor, customer, or done")
            cleaned[key] = value
        elif key == "inside_action_type":
            if value not in {"send_rfqs", "build_quote", "chase_vendor", "enter_order", "none"}:
                raise ApiError("Unknown inside sales task")
            cleaned[key] = value
        elif key == "ball_in_court_locked":
            cleaned[key] = 1 if value else 0
        else:
            cleaned[key] = value.strip() if isinstance(value, str) else value
    return cleaned


def create_job(db: Database, payload: dict, settings) -> dict:
    def run(conn):
        job_id = payload.get("id") or _next_id(conn)
        if conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone():
            raise ApiError(f"Job {job_id} already exists")
        stage = payload.get("stage") or "New / Intake"
        if stage not in STAGES:
            raise ApiError("Unknown stage")
        customer = (payload.get("customer") or "").strip()
        ask = (payload.get("ask") or "").strip()
        if not customer or not ask:
            raise ApiError("Customer and ask are required")
        stamp = now_iso()
        flags = payload.get("flags") or {}
        refs = payload.get("refs") or []
        text = " ".join([ask, " ".join(refs)])
        found = extract_identifiers(text, " ".join(refs))
        conn.execute(
            """
            INSERT INTO jobs (
                id, customer, contact, contact_email, contact_phone, channel, ask,
                opened, last_activity, idle_business_days, stage, kanban_column, stalled,
                owner, next_action, need_date, promise_date, est_value, priority,
                quote_number, po_number, so_number, tracking_number, refs_json, flags_json,
                status, status_reason, outlook_web_link, outlook_conversation_id,
                manual_overrides_json, line_items_json, created_at, updated_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                NULL, NULL, ?, ?, ?, ?, ?, ?
            )
            """,
            (
                job_id,
                customer,
                payload.get("contact"),
                payload.get("contact_email"),
                payload.get("contact_phone"),
                payload.get("channel") or "manual",
                ask,
                stamp[:10],
                stamp,
                0,
                stage,
                column_for(stage),
                payload.get("owner") or "Outside sales",
                payload.get("next_action"),
                payload.get("need_date") or None,
                payload.get("promise_date") or None,
                payload.get("est_value"),
                payload.get("priority"),
                payload.get("quote_number") or found["quote_number"],
                payload.get("po_number") or found["po_number"],
                payload.get("so_number") or found["so_number"],
                payload.get("tracking_number"),
                dumps(refs),
                dumps(flags),
                payload.get("outlook_web_link"),
                payload.get("outlook_conversation_id"),
                dumps({"locked": []}),
                dumps(payload.get("line_items") or []),
                stamp,
                stamp,
            ),
        )
        _insert_event(
            conn,
            job_id,
            event_type="system",
            source="manual",
            body=f"Opened {job_id} for {customer}",
            snippet="Job opened",
            event_ts=stamp,
            external_id=f"manual-open:{job_id}:{stamp}",
        )
        _touch_hermes(conn, settings)
        return _detail(conn, job_id)

    return db.write(run)


def patch_job(db: Database, job_id: str, patch: dict, settings) -> dict:
    cleaned = _coerce_patch(patch)

    def run(conn):
        current = _require_job(conn, job_id)
        overrides = dict(current["manual_overrides"])
        overrides.setdefault("locked", [])
        before_stage = current["stage"]
        before_status = current["status"]
        columns: dict[str, Any] = {}
        for key, value in cleaned.items():
            if key == "status":
                overrides["status"] = value
                _lock(overrides, "status")
                continue
            if key == "status_reason":
                overrides["status_reason"] = value
                continue
            if key == "stage":
                columns["stage"] = value
                columns["kanban_column"] = column_for(value)
                _lock(overrides, "stage", "kanban_column")
            elif key == "kanban_column":
                columns["kanban_column"] = value
                if "stage" not in cleaned:
                    columns["stage"] = COLUMN_STAGE[value]
                _lock(overrides, "kanban_column", "stage")
            elif key == "line_items":
                columns["line_items_json"] = dumps(value)
                _lock(overrides, "line_items")
            elif key == "flags":
                columns["flags_json"] = dumps(value)
                _lock(overrides, "flags")
            elif key == "stalled":
                columns["stalled"] = value
                _lock(overrides, "stalled")
            elif key in {"ball_in_court", "inside_action_type", "inside_action", "ball_in_court_locked"}:
                columns[key] = value
            else:
                columns[key] = value
                _lock(overrides, key)
        handoff = {"ball_in_court", "inside_action_type", "inside_action"} & set(cleaned)
        if "stage" in cleaned:
            columns["ball_in_court_locked"] = 0
        elif handoff and cleaned.get("ball_in_court_locked") != 0:
            columns["ball_in_court_locked"] = 1
        columns["manual_overrides_json"] = dumps(overrides)
        columns["updated_at"] = now_iso()
        _save_job_columns(conn, job_id, columns)
        updated = _detail(conn, job_id)
        bits = []
        if updated["stage"] != before_stage:
            bits.append(f"Stage {before_stage} → {updated['stage']}")
        if updated["status"] != before_status:
            bits.append(f"Urgency {before_status} → {updated['status']} ({updated['status_reason']})")
        if bits:
            _insert_event(
                conn,
                job_id,
                event_type="system",
                source="manual",
                body="; ".join(bits),
                snippet=bits[0],
                event_ts=now_iso(),
            )
            updated = _detail(conn, job_id)
        _touch_hermes(conn, settings)
        return updated

    return db.write(run)


def act(db: Database, job_id: str, action: str, settings) -> dict:
    mapping = {
        "quoted": "Quoted",
        "delivered": "Delivered/Closed",
        "lost": "Lost",
        "reopen": "New / Intake",
    }
    if action not in mapping:
        raise ApiError("Action must be quoted, delivered, lost, or reopen")
    def run(conn):
        current = _require_job(conn, job_id)
        undo = {
            "stage": current["stage"],
            "kanban_column": current["kanban_column"],
            "status": current["status"],
            "status_reason": current["status_reason"],
        }
        stage = mapping[action]
        overrides = dict(current["manual_overrides"])
        _lock(overrides, "stage", "kanban_column")
        if action == "reopen":
            overrides.pop("status", None)
            overrides.pop("status_reason", None)
            locked = [field for field in overrides.get("locked", []) if field != "status"]
            overrides["locked"] = locked
        _save_job_columns(
            conn,
            job_id,
            {
                "stage": stage,
                "kanban_column": column_for(stage),
                "manual_overrides_json": dumps(overrides),
                "updated_at": now_iso(),
            },
        )
        _insert_event(
            conn,
            job_id,
            event_type="system",
            source="manual",
            body=f"Marked {action}",
            snippet=f"Marked {action}",
            event_ts=now_iso(),
        )
        _touch_hermes(conn, settings)
        return {"job": _detail(conn, job_id), "undo": undo}

    return db.write(run)


def add_note(db: Database, job_id: str, body: str) -> dict:
    text = (body or "").strip()
    if not text:
        raise ApiError("Note is empty")

    def run(conn):
        _require_job(conn, job_id)
        stamp = now_iso()
        cur = conn.execute(
            "INSERT INTO job_notes (job_id, body, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (job_id, text, stamp, stamp),
        )
        _save_job_columns(conn, job_id, {"updated_at": stamp})
        return dict(conn.execute("SELECT * FROM job_notes WHERE id = ?", (cur.lastrowid,)).fetchone())

    return db.write(run)


def delete_note(db: Database, job_id: str, note_id: int) -> None:
    def run(conn):
        row = conn.execute(
            "SELECT id FROM job_notes WHERE id = ? AND job_id = ?", (note_id, job_id)
        ).fetchone()
        if row is None:
            raise ApiError("Note not found", 404)
        conn.execute("DELETE FROM job_notes WHERE id = ?", (note_id,))

    db.write(run)


def add_timeline(db: Database, job_id: str, payload: dict) -> dict:
    event_type = payload.get("event_type") or "note"
    allowed = {"email_in", "email_out", "email_draft", "sms_in", "sms_out", "note", "system"}
    if event_type not in allowed:
        raise ApiError("Unknown timeline event type")
    body = (payload.get("body") or "").strip()
    if not body:
        raise ApiError("Timeline entry is empty")

    def run(conn):
        _require_job(conn, job_id)
        stamp = now_iso()
        event_id = _insert_event(
            conn,
            job_id,
            event_type=event_type,
            source="manual",
            sender=payload.get("sender") or "Outside sales",
            body=body,
            snippet=body[:180],
            subject=payload.get("subject"),
            event_ts=payload.get("event_ts") or stamp,
            external_id=f"manual:{job_id}:{stamp}:{event_type}",
        )
        if event_type in {"sms_in", "sms_out"}:
            current = _require_job(conn, job_id)
            if "flags" not in (current["manual_overrides"].get("locked") or []):
                flags = dict(current["flags"])
                flags["sms"] = True
                _save_job_columns(conn, job_id, {"flags_json": dumps(flags), "updated_at": stamp})
        row = conn.execute("SELECT * FROM timeline_events WHERE id = ?", (event_id,)).fetchone()
        item = dict(row)
        item["attachments"] = loads(item.pop("attachments_json", None), [])
        return item

    return db.write(run)


def add_rfq(db: Database, job_id: str, payload: dict) -> dict:
    name = (payload.get("supplier_name") or "").strip()
    if not name:
        raise ApiError("Supplier name is required")
    status = payload.get("status") or "draft"
    if status not in RFQ_STATUSES:
        raise ApiError("Unknown supplier RFQ status")
    branch = payload.get("ship_to_branch") or None
    if branch and branch not in BRANCHES:
        raise ApiError("Ship-to branch must be Warehouse A or Warehouse B")

    def run(conn):
        _require_job(conn, job_id)
        stamp = now_iso()
        price = payload.get("quoted_price")
        if price in ("", None):
            price = None
        else:
            price = float(price)
        cur = conn.execute(
            """
            INSERT INTO supplier_rfqs (
                external_id, job_id, supplier_name, contact_name, contact_email, contact_phone,
                status, quoted_price, lead_time, ship_to_branch, supplier_quote_ref, notes,
                sent_at, last_touch_at, outlook_message_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.get("external_id"),
                job_id,
                name,
                payload.get("contact_name"),
                payload.get("contact_email"),
                payload.get("contact_phone"),
                status,
                price,
                payload.get("lead_time"),
                branch,
                payload.get("supplier_quote_ref"),
                payload.get("notes"),
                payload.get("sent_at"),
                payload.get("last_touch_at") or stamp,
                payload.get("outlook_message_id"),
                stamp,
                stamp,
            ),
        )
        return dict(conn.execute("SELECT * FROM supplier_rfqs WHERE id = ?", (cur.lastrowid,)).fetchone())

    return db.write(run)


def patch_rfq(db: Database, rfq_id: int, payload: dict) -> dict:
    allowed = {
        "supplier_name",
        "contact_name",
        "contact_email",
        "contact_phone",
        "status",
        "quoted_price",
        "lead_time",
        "ship_to_branch",
        "supplier_quote_ref",
        "notes",
        "sent_at",
        "last_touch_at",
        "outlook_message_id",
    }
    unknown = set(payload) - allowed
    if unknown:
        raise ApiError(f"Unknown RFQ field: {', '.join(sorted(unknown))}")
    if "status" in payload and payload["status"] not in RFQ_STATUSES:
        raise ApiError("Unknown supplier RFQ status")
    if payload.get("ship_to_branch") and payload["ship_to_branch"] not in BRANCHES:
        raise ApiError("Ship-to branch must be Warehouse A or Warehouse B")

    def run(conn):
        row = conn.execute("SELECT * FROM supplier_rfqs WHERE id = ?", (rfq_id,)).fetchone()
        if row is None:
            raise ApiError("Supplier RFQ not found", 404)
        columns = []
        values: list[Any] = []
        for key, value in payload.items():
            if key == "quoted_price":
                value = None if value in ("", None) else float(value)
            columns.append(f"{key} = ?")
            values.append(value)
        columns.append("updated_at = ?")
        values.append(now_iso())
        values.append(rfq_id)
        conn.execute(f"UPDATE supplier_rfqs SET {', '.join(columns)} WHERE id = ?", values)
        return dict(conn.execute("SELECT * FROM supplier_rfqs WHERE id = ?", (rfq_id,)).fetchone())

    return db.write(run)


def delete_rfq(db: Database, rfq_id: int) -> None:
    def run(conn):
        row = conn.execute("SELECT id FROM supplier_rfqs WHERE id = ?", (rfq_id,)).fetchone()
        if row is None:
            raise ApiError("Supplier RFQ not found", 404)
        conn.execute("DELETE FROM supplier_rfqs WHERE id = ?", (rfq_id,))

    db.write(run)


def queue_draft(db: Database, job_id: str, payload: dict, settings) -> dict:
    """Queue an unsent Outlook draft. This never sends."""
    draft_type = payload.get("draft_type") or "custom"
    if draft_type not in DRAFT_TYPES:
        raise ApiError("Unknown draft type")
    subject = (payload.get("subject") or "").strip()
    body = (payload.get("body") or "").strip()
    to_recipients = (payload.get("to_recipients") or "").strip()
    if not subject or not body or not to_recipients:
        raise ApiError("To, subject, and body are required")

    def run(conn):
        current = _require_job(conn, job_id)
        stamp = now_iso()
        cur = conn.execute(
            """
            INSERT INTO draft_queue (
                job_id, draft_type, to_recipients, cc_recipients, subject, body,
                reply_to_message_id, status, status_note, created_at, completed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, NULL)
            """,
            (
                job_id,
                draft_type,
                to_recipients,
                payload.get("cc_recipients") or "",
                subject,
                body,
                payload.get("reply_to_message_id"),
                stamp,
            ),
        )
        draft_id = int(cur.lastrowid)
        _insert_event(
            conn,
            job_id,
            event_type="email_draft",
            source="manual",
            sender="Outside sales",
            recipients=to_recipients,
            subject=subject,
            body=body,
            snippet="Queued for Outlook Drafts — not sent",
            event_ts=stamp,
            external_id=f"draft-queue:{draft_id}",
        )
        if "flags" not in (current["manual_overrides"].get("locked") or []):
            flags = dict(current["flags"])
            flags["draft_blocking"] = True
            _save_job_columns(conn, job_id, {"flags_json": dumps(flags)})
        record = dict(conn.execute("SELECT * FROM draft_queue WHERE id = ?", (draft_id,)).fetchone())
        append_outbox(
            settings.hermes_outbox_path,
            {
                "draft_id": draft_id,
                "job_id": job_id,
                "draft_type": draft_type,
                "to": to_recipients,
                "cc": payload.get("cc_recipients") or "",
                "subject": subject,
                "body": body,
                "reply_to_message_id": payload.get("reply_to_message_id"),
                "created_at": stamp,
            },
        )
        _touch_hermes(conn, settings)
        record["send"] = False
        return record

    return db.write(run)


def list_drafts(db: Database, status: str | None = None) -> list[dict]:
    def run(conn):
        if status:
            rows = conn.execute(
                "SELECT * FROM draft_queue WHERE status = ? ORDER BY id", (status,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM draft_queue ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    return db.read(run)


def complete_draft(db: Database, draft_id: int, note: str | None = None) -> dict:
    def run(conn):
        row = conn.execute("SELECT * FROM draft_queue WHERE id = ?", (draft_id,)).fetchone()
        if row is None:
            raise ApiError("Draft not found", 404)
        stamp = now_iso()
        conn.execute(
            """
            UPDATE draft_queue
            SET status = 'drafted_in_outlook', status_note = ?, completed_at = ?
            WHERE id = ?
            """,
            (note or "Saved in Outlook Drafts. Not sent.", stamp, draft_id),
        )
        return dict(conn.execute("SELECT * FROM draft_queue WHERE id = ?", (draft_id,)).fetchone())

    return db.write(run)


def delete_draft(db: Database, draft_id: int) -> None:
    def run(conn):
        row = conn.execute("SELECT * FROM draft_queue WHERE id = ?", (draft_id,)).fetchone()
        if row is None:
            raise ApiError("Draft not found", 404)
        conn.execute(
            "UPDATE draft_queue SET status = 'cancelled', completed_at = ? WHERE id = ?",
            (now_iso(), draft_id),
        )

    db.write(run)


def _digits(value: str | None) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def _match_message(conn, message: dict) -> tuple[str | None, float]:
    subject = message.get("subject") or ""
    body = message.get("body") or ""
    snippet = message.get("snippet") or ""
    sender = message.get("sender") or ""
    sender_address = message.get("sender_address") or ""
    text = "\n".join([subject, body, snippet, sender])
    jobs = [_job_from_row(row) for row in conn.execute("SELECT * FROM jobs")]
    open_jobs = [job for job in jobs if job["kanban_column"] not in {"closed", "lost"}] or jobs

    for match in re.findall(r"\bR-\d{3,}\b", text, flags=re.IGNORECASE):
        for job in jobs:
            if job["id"].lower() == match.lower():
                return job["id"], 1.0

    attachment_names = []
    for item in message.get("attachments") or []:
        if isinstance(item, str):
            attachment_names.append(item)
        elif isinstance(item, dict):
            attachment_names.append(str(item.get("name") or item.get("filename") or ""))
    incoming_rfqs = solicitation_ids(text, " ".join(attachment_names))
    if incoming_rfqs:
        hits = []
        for job in open_jobs:
            owned = solicitation_ids(" ".join(job.get("refs") or []), job.get("ask") or "")
            if incoming_rfqs & owned:
                hits.append(job["id"])
        if len(hits) == 1:
            return hits[0], 0.99
        return None, 0.0

    conversation = message.get("conversation_id")
    if conversation:
        row = conn.execute(
            "SELECT id FROM jobs WHERE outlook_conversation_id = ?", (conversation,)
        ).fetchone()
        if row:
            return row["id"], 0.95
        row = conn.execute(
            """
            SELECT job_id FROM timeline_events
            WHERE conversation_id = ? AND job_id IS NOT NULL
            LIMIT 1
            """,
            (conversation,),
        ).fetchone()
        if row:
            return row["job_id"], 0.9

    found = extract_identifiers(text)
    for field in ("po_number", "quote_number", "so_number"):
        token = found.get(field)
        if not token:
            continue
        hits = [
            job["id"]
            for job in open_jobs
            if (job.get(field) or "").casefold() == token.casefold()
            or token.casefold() in " ".join(job.get("refs") or []).casefold()
        ]
        if len(hits) == 1:
            return hits[0], 0.98
    for job in open_jobs:
        for ref in job.get("refs") or []:
            if ref and len(ref) >= 4 and ref.casefold() in text.casefold():
                return job["id"], 0.85

    email = sender_address.casefold().strip()
    if email and "@" in email:
        hits = [job["id"] for job in open_jobs if (job.get("contact_email") or "").casefold() == email]
        if len(hits) == 1:
            return hits[0], 0.8

    phone = _digits(sender_address) or _digits(sender)
    if len(phone) >= 10:
        hits = [
            job["id"]
            for job in open_jobs
            if _digits(job.get("contact_phone")) == phone
        ]
        if len(hits) == 1:
            return hits[0], 0.75

    sender_name = sender.casefold().strip()
    if len(sender_name) >= 4:
        hits = [
            job["id"]
            for job in open_jobs
            if (job.get("contact") or "").casefold()
            and (job.get("contact") or "").casefold() in sender_name
        ]
        if len(hits) == 1:
            return hits[0], 0.6
        hits = [
            job["id"]
            for job in open_jobs
            if len(job.get("customer") or "") >= 5
            and (job.get("customer") or "").casefold() in text.casefold()
        ]
        if len(hits) == 1:
            return hits[0], 0.55
    return None, 0.0


def _refresh_flags_after_ingest(conn, job_id: str) -> None:
    current = _require_job(conn, job_id)
    locked = set(current["manual_overrides"].get("locked") or [])
    columns: dict[str, Any] = {}
    if "last_activity" not in locked:
        row = conn.execute(
            "SELECT MAX(event_ts) AS ts FROM timeline_events WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row and row["ts"] and (not current.get("last_activity") or row["ts"] > current["last_activity"]):
            columns["last_activity"] = row["ts"]
    if "flags" not in locked:
        flags = dict(current["flags"])
        draft = conn.execute(
            """
            SELECT 1 FROM timeline_events
            WHERE job_id = ? AND event_type = 'email_draft' AND dismissed = 0
            """,
            (job_id,),
        ).fetchone()
        pending = conn.execute(
            "SELECT 1 FROM draft_queue WHERE job_id = ? AND status = 'pending'", (job_id,)
        ).fetchone()
        flags["draft_blocking"] = bool(draft or pending)
        inbound = conn.execute(
            """
            SELECT event_ts, body, subject FROM timeline_events
            WHERE job_id = ? AND event_type = 'email_in'
            ORDER BY event_ts DESC LIMIT 1
            """,
            (job_id,),
        ).fetchone()
        outbound = conn.execute(
            """
            SELECT event_ts FROM timeline_events
            WHERE job_id = ? AND event_type = 'email_out'
            ORDER BY event_ts DESC LIMIT 1
            """,
            (job_id,),
        ).fetchone()
        chasing = False
        if inbound and (not outbound or (inbound["event_ts"] or "") > (outbound["event_ts"] or "")):
            blob = f"{inbound['subject'] or ''} {inbound['body'] or ''}".casefold()
            chasing = any(hint in blob for hint in CHASING_HINTS) or True
            # An inbound with no later outbound is a customer waiting on a reply.
            chasing = True
        flags["customer_chasing_no_reply"] = chasing
        sms = conn.execute(
            """
            SELECT 1 FROM timeline_events
            WHERE job_id = ? AND event_type IN ('sms_in', 'sms_out')
            """,
            (job_id,),
        ).fetchone()
        if sms:
            flags["sms"] = True
        columns["flags_json"] = dumps(flags)
    if "outlook_conversation_id" not in locked:
        row = conn.execute(
            """
            SELECT conversation_id FROM timeline_events
            WHERE job_id = ? AND conversation_id IS NOT NULL
            ORDER BY id DESC LIMIT 1
            """,
            (job_id,),
        ).fetchone()
        if row and row["conversation_id"] and not current.get("outlook_conversation_id"):
            columns["outlook_conversation_id"] = row["conversation_id"]
    if "outlook_web_link" not in locked:
        row = conn.execute(
            """
            SELECT outlook_web_link FROM timeline_events
            WHERE job_id = ? AND outlook_web_link IS NOT NULL
            ORDER BY id DESC LIMIT 1
            """,
            (job_id,),
        ).fetchone()
        if row and row["outlook_web_link"] and not current.get("outlook_web_link"):
            columns["outlook_web_link"] = row["outlook_web_link"]
    if columns:
        columns["updated_at"] = now_iso()
        _save_job_columns(conn, job_id, columns)


def _advance_from_outbound(conn, job_id: str, message: dict) -> None:
    """Move a pre-quote job when Outlook shows a real customer quote or supplier RFQ."""
    current = _require_job(conn, job_id)
    locked = set(current["manual_overrides"].get("locked") or [])
    stage = current["stage"]
    quote = looks_like_customer_quote(message)
    supplier = looks_like_supplier_rfq(message)
    columns: dict[str, Any] = {}
    note = ""
    if quote and stage in PRE_QUOTE_STAGES and "stage" not in locked:
        columns["stage"] = "Quoted"
        columns["kanban_column"] = column_for("Quoted")
        note = quote_sent_note(message)
        found = extract_identifiers(message.get("subject") or "", message.get("body") or "")
        if found.get("quote_number") and not current.get("quote_number") and "quote_number" not in locked:
            columns["quote_number"] = found["quote_number"]
        columns["ball_in_court"] = "customer"
        columns["inside_action_type"] = "none"
        columns["inside_action"] = ""
        columns["ball_in_court_locked"] = 0
    elif supplier and (stage == "New / Intake" or current.get("inside_action_type") == "send_rfqs") and "stage" not in locked:
        columns["stage"] = "RFQ Out"
        columns["kanban_column"] = column_for("RFQ Out")
        columns["ball_in_court"] = "vendor"
        columns["inside_action_type"] = "none"
        columns["inside_action"] = ""
        columns["ball_in_court_locked"] = 0
        note = supplier_rfq_note(message)
    if not columns:
        return
    columns["updated_at"] = now_iso()
    _save_job_columns(conn, job_id, columns)
    _insert_event(
        conn,
        job_id,
        event_type="system",
        source="outlook_com",
        body=note,
        snippet=note,
        event_ts=message.get("event_ts") or now_iso(),
    )


def _resolve_sent_queue_drafts(conn, job_id: str, message: dict) -> None:
    rows = conn.execute(
        "SELECT * FROM draft_queue WHERE job_id = ? AND status = 'drafted_in_outlook'",
        (job_id,),
    ).fetchall()
    outbound_subject = message.get("subject") or ""
    for row in rows:
        if not subjects_match(row["subject"], outbound_subject):
            continue
        stamp = now_iso()
        conn.execute(
            """
            UPDATE draft_queue
            SET status = 'resolved', status_note = ?, completed_at = ?
            WHERE id = ?
            """,
            ("Matched an outbound Outlook message. No longer blocking.", stamp, row["id"]),
        )
        conn.execute(
            "UPDATE timeline_events SET dismissed = 1 WHERE external_id = ?",
            (f"draft-queue:{row['id']}",),
        )


def _reconcile_outlook_drafts(conn, active_ids: set[str]) -> set[str]:
    """Clear Outlook draft events that are no longer in the live Drafts folder."""
    rows = conn.execute(
        """
        SELECT id, job_id, external_id FROM timeline_events
        WHERE event_type = 'email_draft'
          AND source IN ('outlook_com', 'outlook_mcp')
          AND external_id IS NOT NULL
          AND dismissed = 0
        """
    ).fetchall()
    touched: set[str] = set()
    for row in rows:
        if row["external_id"] in active_ids:
            continue
        conn.execute("UPDATE timeline_events SET dismissed = 1 WHERE id = ?", (row["id"],))
        if row["job_id"]:
            touched.add(row["job_id"])
    return touched


def ingest_outlook(db: Database, payload: dict, settings) -> dict:
    messages = payload.get("messages") or payload.get("items") or []
    source = payload.get("source") or "outlook_com"
    if source not in {"outlook_com", "outlook_mcp", "seed", "manual"}:
        source = "outlook_com"
    domains = internal_domains(settings)
    reconcile = bool(payload.get("reconcile_drafts"))
    active_drafts = {str(item) for item in (payload.get("active_draft_external_ids") or []) if item}
    counts = {
        "ingested": 0,
        "duplicate": 0,
        "matched": 0,
        "unmatched": 0,
        "drafts_cleared": 0,
        "stages_advanced": 0,
    }

    def run(conn):
        touched: set[str] = set()
        for message in messages:
            external_id = message.get("external_id") or message.get("entry_id") or message.get("id")
            if external_id and conn.execute(
                "SELECT 1 FROM timeline_events WHERE external_id = ?", (str(external_id),)
            ).fetchone():
                counts["duplicate"] += 1
                continue
            event_type = classify_outlook_event(message, domains)
            job_id, confidence = _match_message(conn, message)
            body = message.get("body") or ""
            snippet = message.get("snippet") or body[:180]
            to_line = message.get("recipients") or message.get("to") or message.get("to_recipients") or ""
            cc_line = message.get("cc") or message.get("cc_recipients") or ""
            recipients = to_line if not cc_line else f"{to_line} | CC: {cc_line}"
            before_stage = None
            if job_id and event_type == "email_out":
                before_stage = _require_job(conn, job_id)["stage"]
            inserted = _insert_event(
                conn,
                job_id,
                event_type=event_type,
                source=source,
                external_id=str(external_id) if external_id else None,
                conversation_id=message.get("conversation_id"),
                sender=message.get("sender") or message.get("sender_name"),
                sender_address=message.get("sender_address") or message.get("sender_email"),
                recipients=recipients,
                subject=message.get("subject"),
                body=body,
                snippet=snippet,
                event_ts=message.get("event_ts") or message.get("received_time") or message.get("sent_on") or now_iso(),
                outlook_web_link=message.get("outlook_web_link"),
                attachments=message.get("attachments") or [],
                matched_confidence=confidence if job_id else 0,
            )
            if inserted is None:
                counts["duplicate"] += 1
                continue
            counts["ingested"] += 1
            if job_id:
                counts["matched"] += 1
                touched.add(job_id)
                if event_type == "email_out":
                    _resolve_sent_queue_drafts(conn, job_id, message)
                    _advance_from_outbound(conn, job_id, message)
                    if _require_job(conn, job_id)["stage"] != before_stage:
                        counts["stages_advanced"] += 1
                elif event_type == "email_internal":
                    _note_internal_quote(conn, job_id, message)
            else:
                counts["unmatched"] += 1
        if reconcile:
            cleared = _reconcile_outlook_drafts(conn, active_drafts)
            counts["drafts_cleared"] = len(cleared)
            touched.update(cleared)
        for job_id in touched:
            _refresh_flags_after_ingest(conn, job_id)
        _record_sync(conn, "outlook", "ok", counts, None)
        _touch_hermes(conn, settings)
        return counts

    return db.write(run)


def _scrub_draft_text(value: object) -> object:
    """Drop private draft-status wording. Ordinary 'draft an RFQ' wording stays."""
    if not isinstance(value, str) or not value:
        return value
    return scrub_outlook_drafts(value)


def _scrub_tree(value):
    if isinstance(value, str):
        return _scrub_draft_text(value)
    if isinstance(value, list):
        return [_scrub_tree(item) for item in value]
    if isinstance(value, dict):
        return {key: _scrub_tree(item) for key, item in value.items()}
    return value


def _note_internal_quote(conn, job_id: str, message: dict) -> None:
    """A teammate built a quote and handed it to outside sales."""
    subject = message.get("subject") or ""
    names = []
    for item in message.get("attachments") or []:
        if isinstance(item, str):
            names.append(item)
        elif isinstance(item, dict):
            names.append(str(item.get("name") or item.get("filename") or ""))
    built = "QUOTE:" in subject.upper() or any(re.search(r"soqu.*\.pdf", name, re.IGNORECASE) for name in names)
    if not built:
        return
    current = _require_job(conn, job_id)
    found = extract_identifiers(subject, message.get("body") or "")
    columns: dict[str, Any] = {
        "ball_in_court": "outside_sales",
        "inside_action_type": "none",
        "inside_action": "",
        "ball_in_court_locked": 0,
        "updated_at": now_iso(),
    }
    if found.get("quote_number") and not current.get("quote_number"):
        columns["quote_number"] = found["quote_number"]
    _save_job_columns(conn, job_id, columns)
    _insert_event(
        conn,
        job_id,
        event_type="system",
        source="outlook_com",
        sender=message.get("sender") or "Inside sales",
        body="Built quote handed to outside sales.",
        snippet="Built quote handed to outside sales.",
        event_ts=message.get("event_ts") or now_iso(),
    )


def redact_job(job: dict) -> dict:
    """Remove mailbox links, drafts, and draft-queue wording."""
    data = _scrub_tree(dict(job))
    data["outlook_web_link"] = None
    data["outlook_conversation_id"] = None
    data["has_draft"] = False
    data["draft_count"] = 0
    data["draft_queue"] = []
    flags = dict(data.get("flags") or {})
    flags.pop("draft_blocking", None)
    flags.pop("drafts", None)
    data["flags"] = flags
    if data.get("timeline_events"):
        events = []
        for event in data["timeline_events"]:
            if event.get("event_type") == "email_draft":
                continue
            item = dict(event)
            item["outlook_web_link"] = None
            events.append(item)
        data["timeline_events"] = events
    return data


def summary(db: Database, hide=None) -> dict:
    def run(conn):
        jobs, _changed = _enrich(conn)
        if hide:
            jobs = [job for job in jobs if not hide(job)]
        return {"inside_sales_counts": inside_sales_counts(jobs), "jobs": len(jobs)}

    return db.write(run)


def ingest_messages(db: Database, payload: dict, settings) -> dict:
    messages = payload.get("messages") or payload.get("items") or []
    source = payload.get("source") or "phone_link"
    if source not in {"phone_link", "mac_imessage", "iphone_shortcut", "manual", "seed"}:
        raise ApiError("source must be phone_link, mac_imessage, or iphone_shortcut")
    counts = {"ingested": 0, "duplicate": 0, "matched": 0, "unmatched": 0}

    def run(conn):
        touched: set[str] = set()
        for message in messages:
            external_id = message.get("external_id") or message.get("guid") or message.get("id")
            if external_id and conn.execute(
                "SELECT 1 FROM timeline_events WHERE external_id = ?", (str(external_id),)
            ).fetchone():
                counts["duplicate"] += 1
                continue
            direction = (message.get("direction") or "in").lower()
            event_type = "sms_out" if direction in {"out", "outgoing", "sent"} else "sms_in"
            job_id, confidence = _match_message(conn, message)
            body = message.get("body") or message.get("text") or ""
            inserted = _insert_event(
                conn,
                job_id,
                event_type=event_type,
                source=source,
                external_id=str(external_id) if external_id else None,
                sender=message.get("sender") or message.get("handle"),
                sender_address=message.get("sender_address") or message.get("phone") or message.get("handle"),
                body=body,
                snippet=(message.get("snippet") or body)[:180],
                event_ts=message.get("event_ts") or now_iso(),
                matched_confidence=confidence if job_id else 0,
                attachments=message.get("attachments") or [],
            )
            if inserted is None:
                counts["duplicate"] += 1
                continue
            counts["ingested"] += 1
            if job_id:
                counts["matched"] += 1
                touched.add(job_id)
            else:
                counts["unmatched"] += 1
        for job_id in touched:
            _refresh_flags_after_ingest(conn, job_id)
        sync_source = "phone_link" if source != "mac_imessage" else "mac_imessage"
        _record_sync(conn, sync_source, "ok", counts, None)
        _touch_hermes(conn, settings)
        return counts

    return db.write(run)


def list_unmatched(db: Database) -> list[dict]:
    def run(conn):
        rows = conn.execute(
            """
            SELECT * FROM timeline_events
            WHERE job_id IS NULL AND dismissed = 0
            ORDER BY event_ts DESC, id DESC
            """
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["attachments"] = loads(item.pop("attachments_json", None), [])
            items.append(item)
        return items

    return db.read(run)


def link_unmatched(db: Database, event_id: int, job_id: str | None, settings, spawn: bool = False, spawn_payload: dict | None = None) -> dict:
    def run(conn):
        event = conn.execute("SELECT * FROM timeline_events WHERE id = ?", (event_id,)).fetchone()
        if event is None:
            raise ApiError("Message not found", 404)
        target = job_id
        if spawn or not target:
            body = event["body"] or event["snippet"] or "New request from a message"
            customer = (spawn_payload or {}).get("customer") or event["sender"] or "Unknown"
            created = create_from_conn(
                conn,
                {
                    "customer": customer,
                    "ask": body[:500],
                    "contact": event["sender"],
                    "contact_phone": event["sender_address"] if event["event_type"].startswith("sms") else None,
                    "contact_email": event["sender_address"] if "@" in (event["sender_address"] or "") else None,
                    "channel": "sms" if event["event_type"].startswith("sms") else "email",
                },
            )
            target = created
        else:
            _require_job(conn, target)
        conn.execute(
            "UPDATE timeline_events SET job_id = ?, matched_confidence = 1, dismissed = 0 WHERE id = ?",
            (target, event_id),
        )
        _insert_event(
            conn,
            target,
            event_type="system",
            source="manual",
            body=f"Linked message {event_id} onto {target}",
            snippet="Message linked",
            event_ts=now_iso(),
        )
        _refresh_flags_after_ingest(conn, target)
        _touch_hermes(conn, settings)
        return _detail(conn, target)

    return db.write(run)


def create_from_conn(conn, payload: dict) -> str:
    job_id = _next_id(conn)
    stamp = now_iso()
    stage = "New / Intake"
    conn.execute(
        """
        INSERT INTO jobs (
            id, customer, contact, contact_email, contact_phone, channel, ask,
            opened, last_activity, idle_business_days, stage, kanban_column, stalled,
            owner, next_action, need_date, promise_date, est_value, priority,
            quote_number, po_number, so_number, tracking_number, refs_json, flags_json,
            status, status_reason, outlook_web_link, outlook_conversation_id,
            manual_overrides_json, line_items_json, created_at, updated_at
        ) VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 0, 'Outside sales', NULL, NULL, NULL, NULL, NULL,
            NULL, NULL, NULL, NULL, '[]', '{}', NULL, NULL, NULL, NULL, ?, '[]', ?, ?
        )
        """,
        (
            job_id,
            payload.get("customer") or "Unknown",
            payload.get("contact"),
            payload.get("contact_email"),
            payload.get("contact_phone"),
            payload.get("channel") or "manual",
            payload.get("ask") or "",
            stamp[:10],
            stamp,
            stage,
            column_for(stage),
            dumps({"locked": []}),
            stamp,
            stamp,
        ),
    )
    return job_id


def dismiss_unmatched(db: Database, event_id: int) -> None:
    def run(conn):
        row = conn.execute("SELECT id FROM timeline_events WHERE id = ?", (event_id,)).fetchone()
        if row is None:
            raise ApiError("Message not found", 404)
        conn.execute("UPDATE timeline_events SET dismissed = 1 WHERE id = ?", (event_id,))

    db.write(run)


def _record_sync(conn, source: str, status: str, counts: dict, error: str | None) -> None:
    stamp = now_iso()
    conn.execute(
        """
        INSERT INTO sync_state (source, last_sync_at, last_status, counts_json, error_message, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(source) DO UPDATE SET
            last_sync_at = excluded.last_sync_at,
            last_status = excluded.last_status,
            counts_json = excluded.counts_json,
            error_message = excluded.error_message,
            updated_at = excluded.updated_at
        """,
        (source, stamp, status, dumps(counts), error, stamp),
    )


def sync_status(db: Database) -> dict:
    def run(conn):
        rows = [dict(row) for row in conn.execute("SELECT * FROM sync_state ORDER BY source")]
        for row in rows:
            row["counts"] = loads(row.pop("counts_json", None), {})
        pending = conn.execute(
            "SELECT * FROM sync_triggers WHERE status = 'pending' ORDER BY id"
        ).fetchall()
        return {
            "sources": rows,
            "pending_triggers": [dict(row) for row in pending],
            "server_time": now_iso(),
        }

    return db.read(run)


def request_sync(db: Database, source: str = "all") -> dict:
    allowed = {"all", "outlook", "phone_link", "mac_imessage"}
    if source not in allowed:
        raise ApiError("Unknown sync source")

    def run(conn):
        cur = conn.execute(
            "INSERT INTO sync_triggers (source, requested_at, status) VALUES (?, ?, 'pending')",
            (source, now_iso()),
        )
        return {"id": int(cur.lastrowid), "source": source, "status": "pending"}

    return db.write(run)


def pending_triggers(db: Database) -> dict:
    def run(conn):
        rows = conn.execute(
            "SELECT * FROM sync_triggers WHERE status = 'pending' ORDER BY id"
        ).fetchall()
        return {"pending": [dict(row) for row in rows]}

    return db.read(run)


def ack_trigger(db: Database, trigger_id: int, payload: dict) -> dict:
    def run(conn):
        row = conn.execute("SELECT * FROM sync_triggers WHERE id = ?", (trigger_id,)).fetchone()
        if row is None:
            raise ApiError("Trigger not found", 404)
        status = payload.get("status") or "ok"
        counts = payload.get("counts") or {}
        error = payload.get("error")
        stamp = now_iso()
        conn.execute(
            """
            UPDATE sync_triggers
            SET status = ?, acknowledged_at = ?, detail = ?
            WHERE id = ?
            """,
            (status, stamp, error, trigger_id),
        )
        source = row["source"]
        sources = ["outlook", "phone_link", "mac_imessage"] if source == "all" else [source]
        for name in sources:
            _record_sync(conn, name, status, counts.get(name, counts), error)
        return {"id": trigger_id, "status": status}

    return db.write(run)


def _touch_hermes(conn, settings) -> dict:
    jobs, _changed = _enrich(conn)
    public = []
    for job in jobs:
        item = _public(job)
        notes = [
            row["body"]
            for row in conn.execute(
                "SELECT body FROM job_notes WHERE job_id = ? ORDER BY id", (job["id"],)
            )
        ]
        last = conn.execute(
            """
            SELECT body FROM timeline_events
            WHERE job_id = ? AND body IS NOT NULL AND body != ''
            ORDER BY event_ts, id
            """,
            (job["id"],),
        ).fetchall()
        item["hermes_notes"] = notes
        item["last_event"] = last[-1]["body"] if last else ""
        public.append(item)
    as_of_row = conn.execute(
        "SELECT last_sync_at FROM sync_state WHERE source = 'requests'"
    ).fetchone()
    payload = build_payload(public, as_of=as_of_row["last_sync_at"] if as_of_row else None)
    write_atomic(settings.hermes_triage_path, payload)
    return payload


def hermes_export(db: Database, settings) -> dict:
    return db.write(lambda conn: _touch_hermes(conn, settings))


def export_requests(db: Database) -> dict:
    def run(conn):
        jobs, _changed = _enrich(conn)
        requests = []
        for job in jobs:
            detail_notes = [
                row["body"]
                for row in conn.execute("SELECT body FROM job_notes WHERE job_id = ? ORDER BY id", (job["id"],))
            ]
            timeline = []
            for row in conn.execute(
                "SELECT * FROM timeline_events WHERE job_id = ? ORDER BY id", (job["id"],)
            ):
                timeline.append(
                    {
                        "event_type": row["event_type"],
                        "source": row["source"],
                        "external_id": row["external_id"],
                        "sender": row["sender"],
                        "sender_address": row["sender_address"],
                        "recipients": row["recipients"],
                        "subject": row["subject"],
                        "body": row["body"],
                        "snippet": row["snippet"],
                        "event_ts": row["event_ts"],
                        "conversation_id": row["conversation_id"],
                        "outlook_web_link": row["outlook_web_link"],
                    }
                )
            rfqs = []
            for row in conn.execute(
                "SELECT * FROM supplier_rfqs WHERE job_id = ? ORDER BY id", (job["id"],)
            ):
                rfqs.append(
                    {
                        "external_id": row["external_id"],
                        "supplier_name": row["supplier_name"],
                        "contact_name": row["contact_name"],
                        "contact_email": row["contact_email"],
                        "contact_phone": row["contact_phone"],
                        "status": row["status"],
                        "quoted_price": row["quoted_price"],
                        "lead_time": row["lead_time"],
                        "ship_to_branch": row["ship_to_branch"],
                        "supplier_quote_ref": row["supplier_quote_ref"],
                        "notes": row["notes"],
                        "sent_at": row["sent_at"],
                        "last_touch_at": row["last_touch_at"],
                    }
                )
            requests.append(
                {
                    "id": job["id"],
                    "customer": job["customer"],
                    "contact": job["contact"],
                    "contact_email": job["contact_email"],
                    "contact_phone": job["contact_phone"],
                    "channel": job["channel"],
                    "ask": job["ask"],
                    "opened": job["opened"],
                    "last_activity": job["last_activity"],
                    "stage": job["stage"],
                    "owner": job["owner"],
                    "next_action": job["next_action"],
                    "need_date": job["need_date"],
                    "promise_date": job["promise_date"],
                    "est_value": job["est_value"],
                    "priority": job["priority"],
                    "quote_number": job["quote_number"],
                    "po_number": job["po_number"],
                    "so_number": job["so_number"],
                    "tracking_number": job["tracking_number"],
                    "refs": job["refs"],
                    "flags": job["flags"],
                    "manual_overrides": job["manual_overrides"],
                    "line_items": job["line_items"],
                    "stalled": job["stalled"],
                    "outlook_web_link": job["outlook_web_link"],
                    "outlook_conversation_id": job["outlook_conversation_id"],
                    "notes": detail_notes,
                    "timeline": timeline,
                    "supplier_rfqs": rfqs,
                }
            )
        return {"exported_at": now_iso(), "requests": requests}

    return db.write(run)


def health(db: Database) -> dict:
    def run(conn):
        count = conn.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"]
        return {
            "ok": True,
            "service": "bay-city-request-triage",
            "version": "2.0.0",
            "jobs": count,
            "time": now_iso(),
            "drafts": "outlook-drafts-only",
        }

    return db.read(run)
