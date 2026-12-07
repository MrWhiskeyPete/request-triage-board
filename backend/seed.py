"""Idempotent importer for requests.json.

Dollar amounts are taken from an explicit field or from a single $ figure in the
job text. They are never invented. Re-running the import does not duplicate jobs,
notes, timeline rows, or supplier RFQs, and it does not overwrite fields the operator
has locked in manual_overrides.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from backend.db import Database, dumps
from backend.refs import extract_identifiers, resolve_est_value
from backend.service import STAGES, column_for, now_iso

ALIASES = {
    "customer": ("customer", "account", "company", "account_name"),
    "contact": ("contact", "contact_name", "buyer"),
    "contact_email": ("contact_email", "email"),
    "contact_phone": ("contact_phone", "phone"),
    "channel": ("channel",),
    "ask": ("ask", "request", "description", "summary", "title"),
    "opened": ("opened", "opened_at", "created"),
    "last_activity": ("last_activity", "updated", "last_touch", "last_activity_at"),
    "stage": ("stage", "status_stage"),
    "owner": ("owner",),
    "next_action": ("next_action", "next"),
    "need_date": ("need_date", "need_by", "due", "due_date"),
    "promise_date": ("promise_date", "promise"),
    "priority": ("priority",),
    "quote_number": ("quote_number", "quote"),
    "po_number": ("po_number", "po"),
    "so_number": ("so_number", "so", "sales_order"),
    "tracking_number": ("tracking_number", "tracking"),
    "outlook_web_link": ("outlook_web_link", "web_link"),
    "outlook_conversation_id": ("outlook_conversation_id", "conversation_id"),
}


STAGE_MAP = {
    "New": "New / Intake",
    "New / Intake": "New / Intake",
    "Needs Quote": "Needs Quote",
    "Researching/RFQ out": "RFQ Out",
    "RFQ Out": "RFQ Out",
    "Waiting on Supplier": "Waiting on Supplier",
    "Quoted": "Quoted",
    "Order/PO": "Order/PO",
    "In fulfillment": "In fulfillment",
    "Delivered/Closed": "Delivered/Closed",
    "Delivered": "Delivered/Closed",
    "Closed": "Delivered/Closed",
    "Lost": "Lost",
}


def load_bundle(path: Path) -> tuple[list[dict], str | None]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data, None
    if isinstance(data, dict):
        for key in ("requests", "jobs", "items"):
            if isinstance(data.get(key), list):
                return data[key], data.get("as_of")
    raise ValueError(f"{path} does not contain a requests list")


def load_document(path: Path) -> list[dict]:
    records, _as_of = load_bundle(path)
    return records


def unwrap_override(value: Any) -> Any:
    """manual_overrides values are either a plain value or {value, date, source}."""
    if isinstance(value, dict) and "value" in value:
        return value.get("value")
    return value


def normalize_flags(raw: object) -> dict:
    if isinstance(raw, list):
        return {str(item): True for item in raw if item}
    if isinstance(raw, dict):
        return {str(key): value for key, value in raw.items()}
    return {}


def normalize_notes(raw: object) -> list[dict]:
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    notes = []
    for item in raw:
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("body") or "").strip()
            if not text:
                continue
            notes.append({"text": text, "date": item.get("date"), "source": item.get("source")})
        elif item is not None and str(item).strip():
            notes.append({"text": str(item).strip(), "date": None, "source": None})
    return notes


def map_stage(stage: object) -> str:
    if isinstance(stage, dict):
        stage = unwrap_override(stage)
    text = str(stage or "").strip()
    if text in STAGE_MAP:
        return STAGE_MAP[text]
    lowered = text.casefold()
    for source, target in STAGE_MAP.items():
        if source.casefold() == lowered:
            return target
    if text in STAGES:
        return text
    return "New / Intake"


def _pick(raw: dict, *keys: str) -> Any:
    for key in keys:
        if key in raw and raw[key] not in (None, ""):
            return raw[key]
    return None


def _normalize_overrides(raw: object) -> dict:
    if not raw:
        return {"locked": []}
    if isinstance(raw, list):
        return {"locked": sorted({str(item) for item in raw})}
    if not isinstance(raw, dict):
        return {"locked": []}
    locked = set(raw.get("locked") or [])
    values: dict[str, Any] = {}
    result: dict[str, Any] = {}
    status = raw.get("status")
    if isinstance(status, dict):
        color = str(status.get("value") or "").lower()
        if color in {"red", "yellow", "green", "gray"}:
            result["status"] = color
            result["status_reason"] = status.get("reason") or "Set by the operator"
            locked.add("status")
    elif isinstance(status, str) and status.lower() in {"red", "yellow", "green", "gray"}:
        result["status"] = status.lower()
        locked.add("status")
    if raw.get("status_reason") and "status_reason" not in result:
        result["status_reason"] = raw["status_reason"]
    for key, value in raw.items():
        if key in {"locked", "status", "status_reason"}:
            continue
        locked.add(str(key))
        if value is not True:
            values[str(key)] = unwrap_override(value)
    result["locked"] = sorted(locked)
    result["_values"] = values
    return result


def normalize_request(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Each request must be an object")
    job: dict[str, Any] = {"id": raw.get("id") or raw.get("job_id")}
    for target, keys in ALIASES.items():
        job[target] = _pick(raw, *keys)
    refs = raw.get("refs") or raw.get("references") or raw.get("ref") or []
    if isinstance(refs, str):
        refs = [part.strip() for part in refs.split(",") if part.strip()]
    job["refs"] = [str(item) for item in refs if isinstance(item, str) or not isinstance(item, dict)]
    job["refs"] = [str(item) for item in job["refs"] if str(item).strip()]
    job["flags"] = normalize_flags(raw.get("flags"))
    job["line_items"] = raw.get("line_items") or raw.get("lines") or []
    job["stalled"] = 1 if raw.get("stalled") else 0
    if job.get("owner") is None:
        job["owner"] = "Outside sales"
    job["channel"] = job.get("channel") or "email"
    job["customer"] = job.get("customer") or "Unknown"
    job["ask"] = job.get("ask") or ""
    job["notes"] = normalize_notes(raw.get("notes") if "notes" in raw else raw.get("note"))
    job["idle_business_days"] = raw.get("idle_business_days")
    note_text = "\n".join(item["text"] for item in job["notes"])
    text_parts = [job["ask"], job.get("next_action") or "", " ".join(job["refs"]), note_text]
    # An explicit numeric field wins. Otherwise one stated $ amount, never a guess among several.
    if any(key in raw and raw.get(key) not in (None, "") for key in ("est_value", "value", "amount", "estimate", "est")):
        job["est_value"] = resolve_est_value(raw, "")
    else:
        job["est_value"] = resolve_est_value({}, "\n".join(text_parts))
    found = extract_identifiers(job["ask"], " ".join(job["refs"]), note_text)
    for field in ("quote_number", "po_number", "so_number"):
        if not job.get(field):
            job[field] = found[field]
    overrides = _normalize_overrides(raw.get("manual_overrides") or raw.get("overrides"))
    for key, value in overrides.get("_values", {}).items():
        if key == "est_value":
            job["est_value"] = resolve_est_value({"est_value": value}, "")
        elif key in job or key in {"stage", "owner", "next_action", "need_date"}:
            job[key] = value
    overrides.pop("_values", None)
    job["stage"] = map_stage(job.get("stage"))
    job["manual_overrides"] = overrides
    job["timeline"] = raw.get("timeline") or raw.get("events") or raw.get("messages") or []
    job["supplier_rfqs"] = raw.get("supplier_rfqs") or raw.get("rfqs") or []
    return job


def import_requests(db: Database, path: Path) -> dict:
    raw_records, as_of = load_bundle(path)
    records = [normalize_request(item) for item in raw_records]

    def run(conn):
        inserted = 0
        updated = 0
        for record in records:
            job_id = record.get("id")
            if not job_id:
                from backend.service import _next_id

                job_id = _next_id(conn)
                record["id"] = job_id
            existing = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            stamp = now_iso()
            if existing is None:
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
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        NULL, NULL, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    (
                        job_id,
                        record["customer"],
                        record.get("contact"),
                        record.get("contact_email"),
                        record.get("contact_phone"),
                        record.get("channel"),
                        record.get("ask") or "",
                        record.get("opened"),
                        record.get("last_activity"),
                        record.get("idle_business_days"),
                        record["stage"],
                        column_for(record["stage"]),
                        record.get("stalled") or 0,
                        record.get("owner"),
                        record.get("next_action"),
                        record.get("need_date"),
                        record.get("promise_date"),
                        record.get("est_value"),
                        record.get("priority"),
                        record.get("quote_number"),
                        record.get("po_number"),
                        record.get("so_number"),
                        record.get("tracking_number"),
                        dumps(record.get("refs") or []),
                        dumps(record.get("flags") or {}),
                        record.get("outlook_web_link"),
                        record.get("outlook_conversation_id"),
                        dumps(record.get("manual_overrides") or {"locked": []}),
                        dumps(record.get("line_items") or []),
                        stamp,
                        stamp,
                    ),
                )
                inserted += 1
            else:
                from backend.db import loads

                overrides = loads(existing["manual_overrides_json"], {}) or {}
                locked = set(overrides.get("locked") or [])
                mapping = {
                    "customer": record["customer"],
                    "contact": record.get("contact"),
                    "contact_email": record.get("contact_email"),
                    "contact_phone": record.get("contact_phone"),
                    "channel": record.get("channel"),
                    "ask": record.get("ask") or "",
                    "opened": record.get("opened"),
                    "last_activity": record.get("last_activity"),
                    "stage": record["stage"],
                    "kanban_column": column_for(record["stage"]),
                    "stalled": record.get("stalled") or 0,
                    "owner": record.get("owner"),
                    "next_action": record.get("next_action"),
                    "need_date": record.get("need_date"),
                    "promise_date": record.get("promise_date"),
                    "est_value": record.get("est_value"),
                    "priority": record.get("priority"),
                    "quote_number": record.get("quote_number"),
                    "po_number": record.get("po_number"),
                    "so_number": record.get("so_number"),
                    "tracking_number": record.get("tracking_number"),
                    "refs_json": dumps(record.get("refs") or []),
                    "flags_json": dumps(record.get("flags") or {}),
                    "outlook_web_link": record.get("outlook_web_link"),
                    "outlook_conversation_id": record.get("outlook_conversation_id"),
                    "line_items_json": dumps(record.get("line_items") or []),
                }
                # Stage and column share a lock. Flags and line items use their public names.
                lock_name = {
                    "refs_json": "refs",
                    "flags_json": "flags",
                    "line_items_json": "line_items",
                    "kanban_column": "stage",
                }
                sets = []
                values = []
                for column, value in mapping.items():
                    name = lock_name.get(column, column)
                    if name in locked or column in locked:
                        continue
                    sets.append(f"{column} = ?")
                    values.append(value)
                if sets:
                    values.append(job_id)
                    conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?", values)
                updated += 1
            _import_children(conn, job_id, record, stamp)
        if as_of:
            conn.execute(
                """
                INSERT INTO sync_state (source, last_sync_at, last_status, counts_json, error_message, updated_at)
                VALUES ('requests', ?, 'ok', ?, NULL, ?)
                ON CONFLICT(source) DO UPDATE SET
                    last_sync_at = excluded.last_sync_at,
                    last_status = 'ok',
                    counts_json = excluded.counts_json,
                    updated_at = excluded.updated_at
                """,
                (str(as_of), dumps({"jobs": len(records)}), now_iso()),
            )
        return {"inserted": inserted, "updated": updated, "total": len(records)}

    return db.write(run)


def _import_children(conn, job_id: str, record: dict, stamp: str) -> None:
    for index, note in enumerate(record.get("notes") or []):
        external_id = f"seed:{job_id}:note:{index}"
        if conn.execute("SELECT 1 FROM job_notes WHERE external_id = ?", (external_id,)).fetchone():
            continue
        if isinstance(note, dict):
            text = note.get("text") or ""
            created = note.get("date") or stamp
        else:
            text = str(note)
            created = stamp
        if text and len(str(created)) == 10:
            created = f"{created}T12:00:00-08:00"
        conn.execute(
            "INSERT INTO job_notes (external_id, job_id, body, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (external_id, job_id, text, created, created),
        )
    for index, event in enumerate(record.get("timeline") or []):
        if not isinstance(event, dict):
            continue
        external_id = event.get("external_id") or f"seed:{job_id}:event:{index}"
        if conn.execute("SELECT 1 FROM timeline_events WHERE external_id = ?", (external_id,)).fetchone():
            continue
        body = event.get("body") or event.get("text") or event.get("event") or ""
        conn.execute(
            """
            INSERT INTO timeline_events (
                job_id, event_type, source, external_id, conversation_id, sender,
                sender_address, recipients, subject, body, snippet, event_ts,
                outlook_web_link, attachments_json, matched_confidence, dismissed, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', 1, 0, ?)
            """,
            (
                job_id,
                event.get("event_type") or event.get("type") or "system",
                event.get("source") or "seed",
                external_id,
                event.get("conversation_id"),
                event.get("sender"),
                event.get("sender_address"),
                event.get("recipients"),
                event.get("subject"),
                body,
                event.get("snippet") or (body[:180] if isinstance(body, str) else ""),
                event.get("event_ts") or event.get("ts") or event.get("date") or stamp,
                event.get("outlook_web_link"),
                stamp,
            ),
        )
    for index, rfq in enumerate(record.get("supplier_rfqs") or []):
        if not isinstance(rfq, dict):
            continue
        external_id = rfq.get("external_id") or f"seed:{job_id}:rfq:{index}"
        if conn.execute("SELECT 1 FROM supplier_rfqs WHERE external_id = ?", (external_id,)).fetchone():
            continue
        conn.execute(
            """
            INSERT INTO supplier_rfqs (
                external_id, job_id, supplier_name, contact_name, contact_email, contact_phone,
                status, quoted_price, lead_time, ship_to_branch, supplier_quote_ref, notes,
                sent_at, last_touch_at, outlook_message_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                external_id,
                job_id,
                rfq.get("supplier_name") or "Supplier",
                rfq.get("contact_name"),
                rfq.get("contact_email"),
                rfq.get("contact_phone"),
                rfq.get("status") or "draft",
                rfq.get("quoted_price"),
                rfq.get("lead_time"),
                rfq.get("ship_to_branch"),
                rfq.get("supplier_quote_ref"),
                rfq.get("notes"),
                rfq.get("sent_at"),
                rfq.get("last_touch_at"),
                rfq.get("outlook_message_id"),
                stamp,
                stamp,
            ),
        )


def main() -> None:
    import os

    from backend.config import Settings
    from backend.db import Database as DB

    settings = Settings.from_env()
    path = settings.requests_json
    if path is None:
        raise SystemExit("REQUESTS_JSON is not set and data/requests.json was not found")
    db = DB(settings.db_path)
    print(import_requests(db, path))
    os.environ.setdefault("DB_PATH", str(settings.db_path))


if __name__ == "__main__":
    main()
