"""Simple 6-step workflow board for inside sales (preview at /flow).

The only write here is "Done, next step" (and a short Undo). It moves a card
one step to the right, stamps last_activity, locks the stage so Outlook
auto-advance and the importer leave it alone, and logs one timeline line.
It never drafts, sends, edits text, deletes jobs, or touches mail or the ERP.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from backend.classifier import PT, business_days_between, parse_date, today_pt
from backend.db import dumps, loads
from backend.service import (
    ApiError,
    _enrich,
    _insert_event,
    _job_from_row,
    _lock,
    _require_job,
    _touch_hermes,
    column_for,
    now_iso,
    redact_job,
)

FLOW_SCHEMA = """
CREATE TABLE IF NOT EXISTS flow_state (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    step TEXT NOT NULL,
    stage_at_set TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS flow_moves (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    from_col TEXT NOT NULL,
    to_col TEXT NOT NULL,
    prev_json TEXT NOT NULL,
    after_stage TEXT NOT NULL,
    event_id INTEGER,
    who TEXT,
    created_at TEXT NOT NULL,
    undone_at TEXT
);
"""

# Six columns, left to right, in pipeline order.
COLUMNS = [
    {"key": "request", "title": "Request", "todo": "Read the request. Get part numbers and quantities, then ask suppliers for prices."},
    {"key": "pricing", "title": "Pricing", "todo": "Get supplier prices, pick the best one, then build the quote."},
    {"key": "quoted", "title": "Quoted / Follow-up", "todo": "Call or email for the PO."},
    {"key": "order", "title": "Order Entered", "todo": "Send order confirmation, create the supplier order in the ERP."},
    {"key": "on_order", "title": "On Order", "todo": "Check promise date with supplier."},
    {"key": "receive", "title": "Receive / Invoice / Ship", "todo": "Receive it, invoice, ship."},
]
COLUMN_KEYS = [c["key"] for c in COLUMNS]
TITLES = {c["key"]: c["title"] for c in COLUMNS}
TITLES.update({"done": "Done", "lost": "Dead / Lost"})

STAGE_TO_FLOW = {
    "New / Intake": "request",
    "Needs Quote": "request",
    "RFQ Out": "pricing",
    "Waiting on Supplier": "pricing",
    "Quoted": "quoted",
    "Order/PO": "order",
    "In fulfillment": "on_order",
    "Delivered/Closed": "done",
    "Lost": "lost",
}
# Stage written when a card is moved INTO a column.
FLOW_TO_STAGE = {
    "pricing": "RFQ Out",
    "quoted": "Quoted",
    "order": "Order/PO",
    "on_order": "In fulfillment",
    "receive": "In fulfillment",  # plus flow_state.step = receive
    "done": "Delivered/Closed",
}
NEXT = {
    "request": "pricing",
    "pricing": "quoted",
    "quoted": "order",
    "order": "on_order",
    "on_order": "receive",
    "receive": "done",
}
# Red after this many business days with no activity in the column.
IDLE_RED = {"request": 2, "pricing": 3, "quoted": 3, "order": 2, "on_order": 5, "receive": 2}
LEGEND = (
    "Red = past the need or promise date, or no activity for: Request 2 days, Pricing 3, "
    "Quoted/Follow-up 3, Order Entered 2, On Order 5, Receive/Invoice/Ship 2 (business days)."
)
WAITING_ON = {
    "inside_sales": "Inside sales",
    "outside_sales": "Outside sales",
    "vendor": "Supplier",
    "customer": "Customer",
    "done": "Nobody",
}
UNDO_SECONDS = 120
STATIC = Path(__file__).resolve().parent / "static_flow"
WRITE_PATH = re.compile(r"/api/flow/(?:jobs/[A-Za-z0-9\-]{1,24}/advance|moves/\d{1,12}/undo)")


def is_flow_write(method: str, path: str) -> bool:
    return method == "POST" and bool(WRITE_PATH.fullmatch(path or ""))


def migrate_flow(conn) -> None:
    conn.executescript(FLOW_SCHEMA)
    conn.commit()


def _flow_steps(conn) -> dict[str, dict]:
    return {row["job_id"]: dict(row) for row in conn.execute("SELECT * FROM flow_state")}


def flow_column(job: dict, steps: dict[str, dict]) -> str:
    stage = job.get("stage") or ""
    state = steps.get(job["id"])
    if state and state.get("step") == "receive" and state.get("stage_at_set") == stage:
        return "receive"
    return STAGE_TO_FLOW.get(stage, "request")


def _red(job: dict, col: str, today: date) -> tuple[bool, str]:
    for key, label in (("promise_date", "Promise date"), ("need_date", "Need date")):
        day = parse_date(job.get(key))
        if day and day < today and col not in {"done", "lost"}:
            return True, f"{label} {day.month}/{day.day} has passed"
    idle = job.get("idle_business_days")
    limit = IDLE_RED.get(col)
    if limit is not None and idle is not None and idle >= limit:
        return True, f"No activity for {idle} business days"
    return False, ""


def _short(text: str | None, limit: int = 110) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _card(job: dict, col: str, today: date) -> dict:
    red, why = _red(job, col, today)
    todo = (job.get("next_action") or "").strip()
    default = next((c["todo"] for c in COLUMNS if c["key"] == col), "")
    return {
        "id": job["id"],
        "customer": job.get("customer") or "",
        "item": _short(job.get("ask")),
        "waiting_on": WAITING_ON.get(job.get("ball_in_court") or "", ""),
        "do_next": _short(todo, 180) if todo else default,
        "column": col,
        "next_column": NEXT.get(col),
        "next_title": TITLES.get(NEXT.get(col) or "", ""),
        "quote": job.get("quote_number") or "",
        "po": job.get("po_number") or "",
        "so": job.get("so_number") or "",
        "promise_date": job.get("promise_date") or "",
        "need_date": job.get("need_date") or "",
        "idle_days": job.get("idle_business_days"),
        "red": red,
        "red_reason": why,
        "hot": str(job.get("priority") or "").strip().lower() == "hot",
        "owner_tag": "",  # reserved: "who's on it" once inside sales is named
    }


def board(db, keep) -> dict:
    def run(conn):
        jobs, _changed = _enrich(conn)
        steps = _flow_steps(conn)
        return jobs, steps

    jobs, steps = db.write(run)
    today = today_pt()
    cols: dict[str, list[dict]] = {key: [] for key in COLUMN_KEYS + ["done", "lost"]}
    for job in jobs:
        if not keep(job):
            continue
        job = redact_job(job)
        col = flow_column(job, steps)
        cols.setdefault(col, []).append(_card(job, col, today))
    for key, cards in cols.items():
        cards.sort(key=lambda c: (not c["hot"], not c["red"], -(c["idle_days"] or 0), c["id"]))
    return {
        "columns": [
            {**c, "count": len(cols[c["key"]]), "red": sum(1 for x in cols[c["key"]] if x["red"]),
             "hot": sum(1 for x in cols[c["key"]] if x["hot"]), "cards": cols[c["key"]]}
            for c in COLUMNS
        ],
        "done": {"count": len(cols["done"]), "cards": cols["done"]},
        "lost": {"count": len(cols["lost"]), "cards": cols["lost"]},
        "legend": LEGEND,
        "as_of": datetime.now(PT).isoformat(timespec="seconds"),
    }


def advance(db, job_id: str, keep, settings, who: str) -> dict:
    def run(conn):
        current = _require_job(conn, job_id)
        if not keep(current):
            raise ApiError(f"Job {job_id} not found", 404)
        steps = _flow_steps(conn)
        col = flow_column(current, steps)
        target = NEXT.get(col)
        if not target:
            raise ApiError("This card is already finished", 409)
        stage = FLOW_TO_STAGE[target]
        prev = {
            "stage": current["stage"],
            "kanban_column": current["kanban_column"],
            "last_activity": current.get("last_activity"),
            "ball_in_court_locked": int(current.get("ball_in_court_locked") or 0),
            "ball_in_court": current.get("ball_in_court"),
            "inside_action_type": current.get("inside_action_type"),
            "inside_action": current.get("inside_action"),
            "manual_overrides_json": dumps(current["manual_overrides"]),
            "updated_at": current.get("updated_at"),
            "flow_state": steps.get(job_id),
        }
        overrides = dict(current["manual_overrides"])
        _lock(overrides, "stage", "kanban_column")
        stamp = now_iso()
        conn.execute(
            """UPDATE jobs SET stage = ?, kanban_column = ?, last_activity = ?,
               ball_in_court_locked = 0, manual_overrides_json = ?, updated_at = ? WHERE id = ?""",
            (stage, column_for(stage), stamp, dumps(overrides), stamp, job_id),
        )
        conn.execute("DELETE FROM flow_state WHERE job_id = ?", (job_id,))
        if target == "receive":
            conn.execute(
                "INSERT INTO flow_state (job_id, step, stage_at_set, updated_at) VALUES (?, 'receive', ?, ?)",
                (job_id, stage, stamp),
            )
        by = "by inside sales" if who == "Inside sales" else "on the admin board"
        text = f"Moved to {TITLES[target]} {by}"
        event_id = _insert_event(
            conn, job_id, event_type="system", source="inside_sales_flow",
            sender=who, body=text, snippet=text, event_ts=stamp,
        )
        cur = conn.execute(
            """INSERT INTO flow_moves (job_id, from_col, to_col, prev_json, after_stage, event_id, who, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (job_id, col, target, dumps(prev), stage, event_id, who, stamp),
        )
        _touch_hermes(conn, settings)
        return {"ok": True, "job_id": job_id, "from": TITLES[col], "to": TITLES[target],
                "move_id": int(cur.lastrowid), "undo_seconds": UNDO_SECONDS}

    return db.write(run)


def undo(db, move_id: int, keep, settings) -> dict:
    def run(conn):
        row = conn.execute("SELECT * FROM flow_moves WHERE id = ?", (move_id,)).fetchone()
        if row is None:
            raise ApiError("Nothing to undo", 404)
        move = dict(row)
        current = _require_job(conn, move["job_id"])
        if not keep(current):
            raise ApiError("Nothing to undo", 404)
        if move["undone_at"]:
            raise ApiError("Already undone", 409)
        made = datetime.fromisoformat(move["created_at"])
        if datetime.now(PT) - made > timedelta(seconds=UNDO_SECONDS):
            raise ApiError("Too late to undo. Ask an admin to move it back.", 409)
        if current["stage"] != move["after_stage"]:
            raise ApiError("The card changed since the move; ask an admin to fix it.", 409)
        prev = loads(move["prev_json"], {})
        conn.execute(
            """UPDATE jobs SET stage = ?, kanban_column = ?, last_activity = ?, ball_in_court_locked = ?,
               ball_in_court = ?, inside_action_type = ?, inside_action = ?,
               manual_overrides_json = ?, updated_at = ? WHERE id = ?""",
            (prev["stage"], prev["kanban_column"], prev.get("last_activity"), prev.get("ball_in_court_locked") or 0,
             prev.get("ball_in_court"), prev.get("inside_action_type"), prev.get("inside_action"),
             prev["manual_overrides_json"], prev.get("updated_at") or now_iso(), move["job_id"]),
        )
        conn.execute("DELETE FROM flow_state WHERE job_id = ?", (move["job_id"],))
        state = prev.get("flow_state")
        if state:
            conn.execute(
                "INSERT INTO flow_state (job_id, step, stage_at_set, updated_at) VALUES (?, ?, ?, ?)",
                (state["job_id"], state["step"], state["stage_at_set"], state["updated_at"]),
            )
        if move.get("event_id"):
            # Only the line this move wrote; nothing else in the timeline is touched.
            conn.execute(
                "DELETE FROM timeline_events WHERE id = ? AND source = 'inside_sales_flow'", (move["event_id"],)
            )
        conn.execute("UPDATE flow_moves SET undone_at = ? WHERE id = ?", (now_iso(), move_id))
        _touch_hermes(conn, settings)
        return {"ok": True, "job_id": move["job_id"], "back_to": TITLES.get(move["from_col"], "")}

    return db.write(run)


def install_flow(api: FastAPI, settings, db, keep_for, role_of) -> None:
    db.write(migrate_flow)

    def page():
        return FileResponse(STATIC / "flow.html", headers={"Cache-Control": "no-store"})

    api.add_api_route("/flow", page, methods=["GET"], include_in_schema=False)
    api.add_api_route("/flow/", page, methods=["GET"], include_in_schema=False)

    @api.get("/api/flow")
    def get_flow(request: Request):
        data = board(db, keep_for(request))
        data["role"] = role_of(request)
        return data

    def _check(request: Request):
        if (request.headers.get("x-flow") or "") != "1":
            return JSONResponse({"detail": "Missing header"}, status_code=400)
        return None

    @api.post("/api/flow/jobs/{job_id}/advance")
    def post_advance(job_id: str, request: Request):
        bad = _check(request)
        if bad:
            return bad
        who = "Inside sales" if role_of(request) == "readonly" else "Admin board"
        return advance(db, job_id, keep_for(request), settings, who)

    @api.post("/api/flow/moves/{move_id}/undo")
    def post_undo(move_id: int, request: Request):
        bad = _check(request)
        if bad:
            return bad
        return undo(db, move_id, keep_for(request), settings)
