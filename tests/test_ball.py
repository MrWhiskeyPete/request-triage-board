"""Ball in court, one RFQ per card, and the branch read-only scope."""

import json
import sqlite3

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.ball import classify_ball_in_court, solicitation_ids
from backend.config import Settings
from backend.db import SCHEMA, Database
from backend.readonly_app import create_readonly_app
from backend.scope import is_excluded_from_readonly


def client(tmp_path, **kwargs) -> TestClient:
    app = create_app(
        Settings(
            host="127.0.0.1",
            port=8770,
            db_path=tmp_path / "board.db",
            hermes_triage_path=tmp_path / "triage.json",
            hermes_outbox_path=tmp_path / "outbox.jsonl",
            requests_json=None,
            api_token=None,
            static_dir=None,
            readonly_exclude_patterns=kwargs.get("extra", ()),
        )
    )
    return TestClient(app)


def _job(board: TestClient, **extra) -> dict:
    payload = {"customer": "Cedar Creek Foods", "ask": "stainless flanges", "owner": "Inside sales"}
    payload.update(extra)
    response = board.post("/api/jobs", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_solicitation_ids_ignore_po_and_quote_numbers():
    assert solicitation_ids("PO ORD-2004 any update?") == set()
    assert solicitation_ids("QT-1008") == set()
    assert solicitation_ids("RFQ RFQ-A1001 and RFQ RFQ-A1002") == {"A1001", "A1002"}
    assert "R012345" in solicitation_ids("see R012345")


def test_classify_inside_sales_buckets_and_handoffs():
    base = {"customer": "Cedar Creek Foods", "ask": "stainless flanges", "refs": [], "flags": {}, "so_number": "", "po_number": ""}
    court, kind, action = classify_ball_in_court({**base, "stage": "New / Intake", "next_action": ""})
    assert (court, kind) == ("inside_sales", "send_rfqs")
    assert "RFQ" in action.upper() or "supplier" in action.lower()

    court, kind, _action = classify_ball_in_court({**base, "stage": "New / Intake", "next_action": "Outside sales to call and decide"})
    assert (court, kind) == ("outside_sales", "none")

    court, kind, action = classify_ball_in_court(
        {
            **base,
            "stage": "RFQ Out",
            "idle_business_days": 2,
            "next_action": "Mark up the vendor quote and send the customer quote. Unsent in Drafts.",
            "refs": ["Maple Components QT-1004", "Ridgeway Industrial QT-1005"],
        }
    )
    assert (court, kind) == ("inside_sales", "build_quote")
    assert "Outlook" not in action
    assert "QT-1004" in action or "Maple Components" in action

    court, kind, action = classify_ball_in_court(
        {**base, "stage": "RFQ Out", "idle_business_days": 3, "stalled": 1, "next_action": "Still waiting"}
    )
    assert (court, kind) == ("inside_sales", "chase_vendor")
    assert "Outlook" not in action

    court, kind, _action = classify_ball_in_court(
        {**base, "stage": "RFQ Out", "idle_business_days": 0, "next_action": "RFQ sent this morning"}
    )
    assert (court, kind) == ("vendor", "none")

    court, kind, _action = classify_ball_in_court(
        {
            **base,
            "stage": "RFQ Out",
            "idle_business_days": 0,
            "next_action": "Send the customer a status note",
            "flags": {"draft_blocking": True},
            "has_draft": True,
        }
    )
    assert (court, kind) == ("outside_sales", "none")

    court, kind, action = classify_ball_in_court(
        {**base, "stage": "Order/PO", "po_number": "ORD-2010", "status": "green", "next_action": "Enter the order in the ERP"}
    )
    assert (court, kind) == ("inside_sales", "enter_order")
    assert "ORD-2010" in action or "the ERP" in action

    court, kind, _action = classify_ball_in_court(
        {
            **base,
            "customer": "Excluded Account",
            "stage": "Order/PO",
            "status": "red",
            "po_number": "ORD-2004",
            "next_action": "Acknowledge PO ORD-2004 in the supplier portal and enter a promise date",
        }
    )
    assert (court, kind) == ("outside_sales", "none")

    court, kind, _action = classify_ball_in_court(
        {**base, "stage": "Order/PO", "so_number": "SO-2001", "status": "green", "next_action": "Shipment is moving"}
    )
    assert (court, kind) == ("vendor", "none")

    court, kind, _action = classify_ball_in_court(
        {**base, "stage": "In fulfillment", "status": "red", "next_action": "Check the dock"}
    )
    assert (court, kind) == ("inside_sales", "chase_vendor")

    court, kind, _action = classify_ball_in_court(
        {**base, "stage": "In fulfillment", "status": "green", "next_action": "Outside sales will deliver the proof of delivery and call the customer"}
    )
    assert (court, kind) == ("outside_sales", "none")

    court, kind, _action = classify_ball_in_court(
        {**base, "stage": "In fulfillment", "status": "green", "next_action": "On the truck"}
    )
    assert (court, kind) == ("vendor", "none")

    court, kind, _action = classify_ball_in_court({**base, "stage": "Quoted", "status": "green", "next_action": "Waiting on the buyer"})
    assert (court, kind) == ("customer", "none")

    court, kind, _action = classify_ball_in_court(
        {**base, "stage": "Quoted", "status": "red", "flags": {"customer_chasing_no_reply": True}, "next_action": ""}
    )
    assert (court, kind) == ("outside_sales", "none")

    for stage in ("Delivered/Closed", "Lost"):
        court, kind, action = classify_ball_in_court({**base, "stage": stage, "next_action": "done"})
        assert (court, kind, action) == ("done", "none", "")


def test_legacy_database_gains_columns_without_losing_rows(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.execute(
        """
        INSERT INTO jobs (
            id, customer, ask, stage, kanban_column, stalled, owner, next_action,
            refs_json, flags_json, manual_overrides_json, line_items_json, created_at, updated_at
        ) VALUES (
            'R-001', 'Cedar Creek Foods', 'Need valves', 'New / Intake', 'new', 0, 'Inside sales',
            'Send supplier RFQs for the valves', '[]', '{}', '{}', '[]',
            '2026-11-01T00:00:00', '2026-11-01T00:00:00'
        )
        """
    )
    conn.commit()
    conn.close()

    db = Database(path)
    row = db.read(lambda c: c.execute("SELECT customer, ask, ball_in_court, inside_action_type, ball_in_court_locked FROM jobs").fetchone())
    assert row["customer"] == "Cedar Creek Foods"
    assert row["ask"] == "Need valves"
    assert row["ball_in_court"] == "inside_sales"
    assert row["inside_action_type"] == "send_rfqs"
    assert row["ball_in_court_locked"] == 0

    db.write(
        lambda c: c.execute(
            "UPDATE jobs SET ball_in_court = '', inside_action_type = 'none', inside_action = '', ball_in_court_locked = 1"
        )
    )
    from backend.ball import backfill_ball

    assert db.write(backfill_ball) == 0
    locked = db.read(lambda c: c.execute("SELECT ball_in_court, ball_in_court_locked FROM jobs").fetchone())
    assert locked["ball_in_court"] == ""
    assert locked["ball_in_court_locked"] == 1


def test_auto_clear_and_one_rfq_per_card(tmp_path):
    board = client(tmp_path)
    first = _job(board, customer="Meadowland Municipal", ask="Open requests", refs=["RFQ-A1001"], stage="Quoted")
    second = _job(board, customer="Meadowland Municipal", ask="Open requests", refs=["RFQ-A1002"], stage="New / Intake")
    stray = board.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "rfq-other",
                    "folder": "inbox",
                    "subject": "Open requests",
                    "body": "Please price RFQ-A1003 for Meadowland Municipal",
                    "sender": "Customer buyer",
                    "sender_address": "buyer@customer.example",
                }
            ]
        },
    ).json()
    assert stray["unmatched"] == 1
    assert board.get(f"/api/jobs/{first['id']}").json()["stage"] == "Quoted"

    matched = board.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "rfq-23702",
                    "folder": "inbox",
                    "subject": "Open requests",
                    "body": "Update on RFQ RFQ-A1002",
                    "sender": "Customer buyer",
                    "sender_address": "buyer@customer.example",
                }
            ]
        },
    ).json()
    assert matched["matched"] == 1
    detail = board.get(f"/api/jobs/{second['id']}").json()
    assert any(event["body"] and "RFQ-A1002" in event["body"] for event in detail["timeline_events"])
    untouched = board.get(f"/api/jobs/{first['id']}").json()
    assert not any(event["body"] and "RFQ-A1002" in (event["body"] or "") for event in untouched["timeline_events"])

    fresh = _job(board, customer="North Harbor Marine", ask="Send flanges", refs=["RFQ-A1004"], stage="New / Intake")
    sent = board.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "kevin-rfq",
                    "folder": "inbox",
                    "subject": "RFQ-A1004 North Harbor Marine",
                    "body": "Request for quote RFQ-A1004 for North Harbor Marine flanges",
                    "sender": "Kevin Ramey",
                    "sender_address": "inside@example.com",
                    "to": "quotes@vendor.example",
                    "event_ts": "2026-11-20T16:00:00-08:00",
                }
            ]
        },
    ).json()
    assert sent["matched"] == 1
    after = board.get(f"/api/jobs/{fresh['id']}").json()
    assert after["stage"] == "RFQ Out"
    assert after["ball_in_court"] == "vendor"
    assert after["inside_action_type"] == "none"
    assert after["ball_in_court_locked"] in (0, False)

    quoted = _job(
        board,
        customer="Fallbrook PUD",
        ask="Build the valve quote",
        stage="RFQ Out",
        next_action="Vendor quote received",
    )
    board.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "kevin-quote",
                    "folder": "inbox",
                    "subject": "QUOTE: QT-1008 Fallbrook PUD",
                    "body": "Built the Fallbrook PUD quote",
                    "sender": "Kevin Ramey",
                    "sender_address": "inside@example.com",
                    "to": "outside@example.com",
                    "attachments": ["vendor-quote-1008.pdf"],
                }
            ]
        },
    )
    handed = board.get(f"/api/jobs/{quoted['id']}").json()
    assert handed["ball_in_court"] == "outside_sales"
    assert handed["inside_action_type"] == "none"
    assert handed["quote_number"] in {"QT-1008", "1008"}
    assert any("handed to outside sales" in (event["body"] or "") for event in handed["timeline_events"])

    customer_quote = _job(board, customer="Harborview Works", ask="Gearbox", stage="New / Intake")
    board.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "outside-quote",
                    "folder": "sent",
                    "subject": "Harborview Works quote QT-1001",
                    "body": "Please find our quote for Harborview Works",
                    "sender": "Outside sales",
                    "sender_address": "outside@example.com",
                    "to": "buyer@customer.example",
                }
            ]
        },
    )
    sent_quote = board.get(f"/api/jobs/{customer_quote['id']}").json()
    assert sent_quote["stage"] == "Quoted"
    assert sent_quote["ball_in_court"] == "customer"
    assert sent_quote["inside_action_type"] == "none"


def test_admin_handoff_locks_until_unlocked_or_stage_changes(tmp_path):
    board = client(tmp_path)
    job = _job(board, stage="New / Intake", next_action="Send supplier RFQs for the flanges")
    saved = board.patch(
        f"/api/jobs/{job['id']}",
        json={"ball_in_court": "outside_sales", "inside_action_type": "none", "inside_action": "Outside sales will call"},
    ).json()
    assert saved["ball_in_court"] == "outside_sales"
    assert saved["ball_in_court_locked"] == 1
    board.patch(f"/api/jobs/{job['id']}", json={"next_action": "Send supplier RFQs today"})
    held = board.get(f"/api/jobs/{job['id']}").json()
    assert held["ball_in_court"] == "outside_sales"
    assert held["ball_in_court_locked"] == 1

    unlocked = board.patch(f"/api/jobs/{job['id']}", json={"ball_in_court_locked": False}).json()
    assert unlocked["ball_in_court_locked"] in (0, False)
    assert unlocked["ball_in_court"] == "inside_sales"
    assert unlocked["inside_action_type"] == "send_rfqs"

    board.patch(f"/api/jobs/{job['id']}", json={"ball_in_court": "vendor", "inside_action": "Leave it"})
    moved = board.patch(f"/api/jobs/{job['id']}", json={"stage": "Quoted"}).json()
    assert moved["ball_in_court_locked"] in (0, False)
    assert moved["ball_in_court"] == "customer"


def test_readonly_blocks_writes_and_strips_draft_language(tmp_path):
    board = client(tmp_path)
    job = _job(board, customer="Harborview Works", ask="Clamps")
    board.patch(
        f"/api/jobs/{job['id']}",
        json={"flags": {"draft_blocking": True}, "next_action": "Reply unsent in Outlook Drafts"},
    )
    headers = {"X-Triage-Role": "readonly"}
    assert board.post("/api/jobs", json={"customer": "X", "ask": "Y"}, headers=headers).status_code == 403
    assert board.patch(f"/api/jobs/{job['id']}", json={"ask": "nope"}, headers=headers).status_code == 403
    assert board.put(f"/api/jobs/{job['id']}", json={"ask": "nope"}, headers=headers).status_code == 403
    assert board.delete(f"/api/jobs/{job['id']}/notes/1", headers=headers).status_code == 403
    board.post(f"/api/jobs/{job['id']}/notes", json={"body": "Status reply saved as an outlook draft (not sent)."})
    detail = board.get(f"/api/jobs/{job['id']}", headers=headers).json()
    blob = json.dumps(detail).lower()
    assert "outlook draft" not in blob
    listed = json.dumps(board.get("/api/jobs", headers=headers).json()).lower()
    assert "outlook draft" not in listed
    assert "draft_blocking" not in (detail.get("flags") or {})
    assert detail["draft_queue"] == []
    assert detail["outlook_web_link"] is None
    summary = board.get("/api/summary", headers=headers).json()["inside_sales_counts"]
    for key in ("send_rfqs", "build_quote", "chase_vendor", "enter_order", "total_inside_sales", "waiting_outside_sales", "waiting_vendor", "waiting_customer", "done"):
        assert key in summary
    admin_summary = board.get("/api/summary").json()["inside_sales_counts"]
    assert set(admin_summary) == set(summary)


BRANCH_CUSTOMERS = [
    "Excluded Account",
    "Excluded Account",
    "Excluded Account District",
    "Excluded Account",
    "Excluded Account",
    "Excluded Account",
    "Excluded Account",
]


def test_branch_readonly_hides_excluded_accounts(tmp_path):
    settings = Settings(
        host="127.0.0.1",
        port=8770,
        db_path=tmp_path / "board.db",
        hermes_triage_path=tmp_path / "triage.json",
        hermes_outbox_path=tmp_path / "outbox.jsonl",
        requests_json=None,
        api_token=None,
        static_dir=None,
        readonly_exclude_patterns=("excluded account", "kimball"),
    )
    admin = TestClient(create_app(settings))
    kept = _job(admin, customer="Cedar Creek Foods", ask="vibration transmitter", est_value=100)
    hidden = [_job(admin, customer=name, ask="Branch account", est_value=5000) for name in BRANCH_CUSTOMERS]
    email_jobs = [
        _job(admin, customer="Excluded Account", ask="Isolators", contact_email="buyer@excluded.example"),
        _job(admin, customer="Excluded Account", ask="Gases", contact_email="buyer@excluded.example"),
        _job(admin, customer="Kimball Pump", ask="A special account"),
    ]
    hidden_ids = {job["id"] for job in hidden + email_jobs}

    readonly = TestClient(create_readonly_app(settings))
    listed = readonly.get("/api/jobs?include_closed=true").json()["jobs"]
    assert {job["id"] for job in listed} == {kept["id"]}
    assert {job["customer"] for job in listed} == {"Cedar Creek Foods"}
    assert sum(job["est_value"] or 0 for job in listed) == 100
    counts = readonly.get("/api/summary").json()
    assert counts["jobs"] == 1
    assert counts["inside_sales_counts"]["total_inside_sales"] == 1
    assert counts["inside_sales_counts"]["send_rfqs"] == 1
    for job in hidden + email_jobs:
        assert readonly.get(f"/api/jobs/{job['id']}").status_code == 404
        assert admin.get(f"/view/api/jobs/{job['id']}").status_code == 404
        assert admin.get(f"/triage/view/api/jobs/{job['id']}").status_code == 404
    assert "Excluded Account" not in {job["customer"] for job in readonly.get("/api/export/hermes").json()["jobs"]}

    everyone = admin.get("/api/jobs?include_closed=true").json()["jobs"]
    assert hidden_ids <= {job["id"] for job in everyone}
    assert admin.get("/api/summary").json()["jobs"] == 1 + len(hidden_ids)
    for job in hidden + email_jobs:
        assert admin.get(f"/api/jobs/{job['id']}").status_code == 200

    branch = admin.get("/api/jobs?include_closed=true&scope=branch").json()["jobs"]
    assert {job["id"] for job in branch} == {kept["id"]}
    assert admin.get("/api/summary?scope=branch").json()["jobs"] == 1
    assert admin.get("/api/jobs?include_closed=true&scope=all").json()["jobs"]
    assert len(admin.get("/api/jobs?include_closed=true&scope=all").json()["jobs"]) == len(everyone)
    hermes = admin.get("/api/export/hermes").json()
    assert any(job["customer"] == "Excluded Account" for job in hermes["jobs"])
    assert is_excluded_from_readonly({"customer": "Excluded Account", "ask": "", "refs": [], "contact_email": ""}, extra_patterns=("excluded account",))
    assert not is_excluded_from_readonly({"customer": "Cedar Creek Foods", "ask": "a pump", "refs": [], "contact_email": "buyer@customer.example"})
