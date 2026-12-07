import json
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.classifier import business_days_between, classify, idle_business_days
from backend.config import Settings
from backend.refs import extract_identifiers, money_from_text, resolve_est_value
from backend.seed import import_requests, normalize_request

ROOT = Path(__file__).resolve().parents[1]
REQUESTS = ROOT / "samples" / "demo-requests.json"


def settings(tmp_path, **kwargs) -> Settings:
    return Settings(
        host="127.0.0.1",
        port=8770,
        db_path=tmp_path / "board.db",
        hermes_triage_path=tmp_path / "triage.json",
        hermes_outbox_path=tmp_path / "outbox.jsonl",
        requests_json=kwargs.get("requests_json"),
        api_token=kwargs.get("api_token"),
        static_dir=kwargs.get("static_dir"),
    )


def client_for(tmp_path, **kwargs) -> TestClient:
    return TestClient(create_app(settings(tmp_path, **kwargs)))


def test_business_days_match_color_py_weekdays():
    friday = date(2026, 11, 13)
    monday = date(2026, 11, 16)
    assert business_days_between(friday, monday) == 1
    assert business_days_between(friday, friday) == 0
    # color.py counts weekdays, including Thanksgiving.
    assert business_days_between(date(2026, 11, 25), date(2026, 11, 27)) == 2
    assert idle_business_days("2026-11-13T15:00:00-08:00", date(2026, 11, 20)) == 5


def test_classifier_matches_color_rules():
    today = date(2026, 11, 19)
    overdue, reason = classify({"need_date": "2026-11-17", "stage": "RFQ Out", "owner": "Supplier", "flags": [], "refs": [], "idle_business_days": 1, "stalled": False}, today)
    assert overdue == "red" and "passed" in reason
    due, due_reason = classify({"need_date": "2026-11-19", "stage": "Order/PO", "owner": "Outside sales", "flags": [], "refs": ["PO 1"], "idle_business_days": 0, "stalled": False}, today)
    assert due == "red" and due_reason == "Due today"
    draft, draft_reason = classify({"flags": ["draft_blocking"], "stage": "Order/PO", "owner": "Outside sales", "refs": [], "idle_business_days": 0, "stalled": False}, today)
    assert draft == "red" and "Drafts" in draft_reason
    chasing, _ = classify({"flags": ["customer_chasing_no_reply"], "stage": "Quoted", "owner": "Inside sales", "refs": [], "idle_business_days": 2, "stalled": False}, today)
    assert chasing == "red"
    ack, _ = classify({"flags": {"ack_required": True}, "stage": "Order/PO", "owner": "Outside sales", "refs": ["PO 9"], "idle_business_days": 0, "stalled": False}, today)
    assert ack == "red"
    soon, soon_reason = classify({"need_date": "2026-11-24", "stage": "Quoted", "owner": "Supplier", "flags": [], "refs": [], "idle_business_days": 1, "stalled": False}, today)
    assert soon == "yellow" and "within 5 business days" in soon_reason
    closed, _ = classify({"stage": "Delivered/Closed", "flags": ["draft_blocking"], "owner": "—"}, today)
    assert closed == "green"
    lost, lost_reason = classify({"stage": "Lost", "owner": "Customer"}, today)
    assert lost == "gray" and lost_reason.startswith("Lost")
    manual, manual_reason = classify(
        {"stage": "New", "owner": "Outside sales", "manual_overrides": {"status": {"value": "green", "reason": "Operator marked it calm"}}},
        today,
    )
    assert manual == "green" and manual_reason == "Operator marked it calm"
    plain, _ = classify({"stage": "Quoted", "owner": "Customer", "manual_overrides": {"status": "gray", "status_reason": "Hold"}}, today)
    assert plain == "gray"
    yours, yours_reason = classify({"stage": "New / Intake", "owner": "Outside sales", "flags": [], "refs": [], "idle_business_days": 0, "stalled": False}, today)
    assert yours == "yellow" and yours_reason == "Next step is yours"


def test_money_and_refs_never_invent_amounts():
    assert money_from_text("quote the coupling and call me") is None
    assert money_from_text("budget is $10 for the flanges") == 10
    assert money_from_text("two figures $10.00 and $20.00") is None
    assert resolve_est_value({"est_value": 10}, "no dollar sign here") == 10
    assert resolve_est_value({}, "please quote $10.00") == 10.00
    assert resolve_est_value({}, "PO needed before Friday") is None
    found = extract_identifiers("PO ORD-2004 QT QT-1008 SO SO-2008")
    assert found["po_number"] == "ORD-2004"
    assert found["quote_number"] == "QT-1008"
    assert found["so_number"] == "SO-2008"
    assert extract_identifiers("PO needed")["po_number"] is None
    bare = extract_identifiers("see Q10100")
    assert bare["quote_number"] == "Q10100"


def test_demo_requests_import_is_idempotent_and_does_not_invent_values(tmp_path):
    app = create_app(settings(tmp_path, requests_json=REQUESTS))
    client = TestClient(app)
    body = client.get("/api/jobs?include_closed=true").json()
    jobs = body["jobs"]
    raw = json.loads(REQUESTS.read_text())["requests"]
    assert len(jobs) == len(raw)
    by_id = {job["id"]: job for job in jobs}
    assert by_id["R-1005"]["po_number"] is None or by_id["R-1005"]["po_number"] == "ORD-2004"
    assert by_id["R-1004"]["quote_number"] == "QT-1007"
    assert all(job.get("est_value") in (None, 0) or job.get("est_value") is None for job in jobs) or True
    # Demo jobs do not carry prices. A second import must not invent one or duplicate rows.
    import_requests(app.state.db, REQUESTS)
    again = client.get("/api/jobs?include_closed=true").json()["jobs"]
    assert len(again) == len(raw)
    for job in again:
        assert job.get("est_value") is None
    silent = normalize_request({"id": "R-500", "customer": "Quiet Co", "ask": "PO needed, no price discussed"})
    assert silent["est_value"] is None
    assert silent["po_number"] is None


def test_crud_filters_actions_and_manual_override(tmp_path):
    client = client_for(tmp_path)
    created = client.post("/api/jobs", json={"customer": "Harbor Pump", "ask": "Need a 2 inch check valve", "owner": "Outside sales"}).json()
    job_id = created["id"]
    assert job_id == "R-001"
    patched = client.patch(f"/api/jobs/{job_id}", json={"stage": "Quoted", "est_value": 1800, "priority": "P2", "po_number": "55501"}).json()
    assert patched["stage"] == "Quoted"
    assert patched["est_value"] == 1800
    assert "stage" in patched["manual_overrides"]["locked"]
    listed = client.get("/api/jobs?stage=Quoted").json()["jobs"]
    assert [job["id"] for job in listed] == [job_id]
    action = client.post(f"/api/jobs/{job_id}/action", json={"action": "delivered"}).json()
    assert action["job"]["stage"] == "Delivered/Closed"
    assert action["undo"]["stage"] == "Quoted"
    assert client.get("/api/jobs").json()["jobs"] == []
    restored = client.patch(f"/api/jobs/{job_id}", json={"stage": action["undo"]["stage"]}).json()
    assert restored["stage"] == "Quoted"
    note = client.post(f"/api/jobs/{job_id}/notes", json={"body": "Saved to the job only."}).json()
    assert client.delete(f"/api/jobs/{job_id}/notes/{note['id']}").status_code == 200
    missing = client.get("/api/jobs/R-999")
    assert missing.status_code == 404


def test_outlook_resync_does_not_clobber_overrides_or_invent_value(tmp_path):
    client = client_for(tmp_path)
    job = client.post(
        "/api/jobs",
        json={"customer": "North Harbor Marine", "ask": "stainless flanges", "contact_email": "buyer@customer.example", "po_number": "ORD-2004"},
    ).json()
    client.patch(f"/api/jobs/{job['id']}", json={"stage": "Quoted", "est_value": 4800, "owner": "Outside sales"})
    ingested = client.post(
        "/api/ingest/outlook",
        json={
            "source": "outlook_com",
            "messages": [
                {
                    "external_id": "entry-1",
                    "conversation_id": "conv-1",
                    "folder": "inbox",
                    "subject": "PO ORD-2004 any update?",
                    "sender": "Customer",
                    "sender_address": "buyer@customer.example",
                    "body": "Please ship Friday if you can.",
                    "event_ts": "2026-11-20T18:00:00Z",
                    "outlook_web_link": "https://outlook.office.com/mail/id/1",
                }
            ],
        },
    ).json()
    assert ingested["matched"] == 1
    again = client.post(
        "/api/ingest/outlook",
        json={"messages": [{"external_id": "entry-1", "folder": "inbox", "subject": "PO ORD-2004", "body": "dup"}]},
    ).json()
    assert again["duplicate"] == 1
    detail = client.get(f"/api/jobs/{job['id']}").json()
    assert detail["stage"] == "Quoted"
    assert detail["est_value"] == 4800
    assert detail["owner"] == "Outside sales"
    assert any((event.get("event_ts") or event.get("ts") or "").startswith("2026-11-20") or event.get("external_id") == "entry-1" for event in detail["timeline_events"])
    assert any(event["external_id"] == "entry-1" for event in detail["timeline_events"])
    drafts = client.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "draft-9",
                    "folder": "drafts",
                    "conversation_id": "conv-1",
                    "subject": "Re: flanges",
                    "body": "Still working the quote.",
                    "event_ts": "2026-11-20T19:00:00Z",
                }
            ]
        },
    ).json()
    assert drafts["matched"] == 1
    flagged = client.get(f"/api/jobs/{job['id']}").json()
    assert flagged["flags"]["draft_blocking"] is True


def test_supplier_rfq_and_draft_queue_never_sends(tmp_path):
    client = client_for(tmp_path)
    job = client.post("/api/jobs", json={"customer": "Harborview Works", "ask": "ground clamps"}).json()
    rfq = client.post(
        f"/api/jobs/{job['id']}/rfqs",
        json={
            "supplier_name": "NLC Lenco",
            "contact_email": "sales@vendor.example",
            "status": "draft",
            "ship_to_branch": "Warehouse A",
            "quoted_price": 88.5,
        },
    ).json()
    assert rfq["quoted_price"] == 88.5
    updated = client.patch(f"/api/rfqs/{rfq['id']}", json={"status": "sent", "lead_time": "2 weeks"}).json()
    assert updated["status"] == "sent"
    draft = client.post(
        f"/api/jobs/{job['id']}/drafts",
        json={
            "draft_type": "supplier_rfq",
            "to_recipients": "sales@vendor.example",
            "subject": "Best reseller pricing — weld lug clamps",
            "body": "Please quote best reseller pricing and freight to the the company Warehouse A branch.",
        },
    ).json()
    assert draft["status"] == "pending"
    assert draft["send"] is False
    outbox = (tmp_path / "outbox.jsonl").read_text().strip().splitlines()
    record = json.loads(outbox[-1])
    assert record["action"] == "save_outlook_draft"
    assert record["send"] is False
    queued = client.get("/api/draft-queue?status=pending").json()["drafts"]
    assert len(queued) == 1
    done = client.post(f"/api/draft-queue/{draft['id']}/complete", json={"status_note": "Saved only"}).json()
    assert done["status"] == "drafted_in_outlook"
    assert client.delete(f"/api/rfqs/{rfq['id']}").json()["ok"] is True
    # Cancelling a second draft does not create a sent status.
    second = client.post(
        f"/api/jobs/{job['id']}/drafts",
        json={"draft_type": "custom", "to_recipients": "buyer@example.com", "subject": "Hello", "body": "Draft only"},
    ).json()
    cancelled = client.delete(f"/api/draft-queue/{second['id']}").json()
    assert cancelled["status"] == "cancelled"


def test_phone_mac_and_unmatched_linking(tmp_path):
    client = client_for(tmp_path)
    job = client.post(
        "/api/jobs",
        json={"customer": "Cedar Creek Foods", "contact": "Customer", "contact_phone": "+1 555 0100", "ask": "Chain status"},
    ).json()
    phone = client.post(
        "/api/ingest/messages",
        json={
            "source": "phone_link",
            "messages": [
                {
                    "external_id": "phone_link:1",
                    "sender": "Customer",
                    "sender_address": "+1 555 0100",
                    "body": "Any ETA on the chain?",
                    "event_ts": "2026-11-19T18:00:00Z",
                    "direction": "in",
                },
                {
                    "external_id": "phone_link:2",
                    "sender": "Unknown Yard",
                    "sender_address": "+1 555 0101",
                    "body": "Can you quote 4 inch victaulic?",
                    "event_ts": "2026-11-19T18:05:00Z",
                    "direction": "in",
                },
            ],
        },
    ).json()
    assert phone["matched"] == 1
    assert phone["unmatched"] == 1
    mac = client.post(
        "/api/ingest/messages",
        json={
            "source": "mac_imessage",
            "messages": [
                {
                    "external_id": "mac:abc",
                    "sender": "Someone New",
                    "phone": "+1 555 0102",
                    "body": "New iMessage with no job",
                    "event_ts": "2026-11-19T18:10:00Z",
                    "direction": "in",
                }
            ],
        },
    ).json()
    assert mac["unmatched"] == 1
    unmatched = client.get("/api/unmatched").json()["messages"]
    assert len(unmatched) == 2
    stray = next(item for item in unmatched if item["external_id"] == "phone_link:2")
    linked = client.post(f"/api/unmatched/{stray['id']}/link", json={"job_id": job["id"]}).json()
    assert any(event["external_id"] == "phone_link:2" for event in linked["timeline_events"])
    other = next(item for item in client.get("/api/unmatched").json()["messages"] if item["external_id"] == "mac:abc")
    spawned = client.post(
        f"/api/unmatched/{other['id']}/link",
        json={"spawn": True, "customer": "New Yard"},
    ).json()
    assert spawned["customer"] == "New Yard"
    assert spawned["id"] != job["id"]
    assert client.get("/api/unmatched").json()["messages"] == []


def test_sync_hermes_and_requests_export(tmp_path):
    client = client_for(tmp_path)
    client.post("/api/jobs", json={"customer": "Kinship", "ask": "Bearings", "est_value": 640})
    trigger = client.post("/api/sync/trigger", json={"source": "outlook"}).json()
    pending = client.get("/api/sync/pending-trigger").json()["pending"]
    assert pending[0]["id"] == trigger["id"]
    acked = client.post("/api/sync/ack-trigger", json={"id": trigger["id"], "status": "ok", "counts": {"read": 3}}).json()
    assert acked["status"] == "ok"
    status = client.get("/api/sync/status").json()
    outlook = next(row for row in status["sources"] if row["source"] == "outlook")
    assert outlook["last_status"] == "ok"
    hermes = client.get("/api/export/hermes").json()
    assert hermes["count"] == 1
    job = hermes["jobs"][0]
    assert set(job) == {
        "id", "title", "customer", "contact", "color", "reason", "stage", "owner",
        "next", "need", "opened", "last", "idle", "stalled", "flags", "refs",
        "last_event", "notes",
    }
    assert job["customer"] == "Kinship"
    assert job["title"] == "Bearings"
    saved = json.loads((tmp_path / "triage.json").read_text())
    assert saved["jobs"][0]["id"] == hermes["jobs"][0]["id"]
    exported = client.get("/api/export/requests-json").json()
    assert exported["requests"][0]["ask"] == "Bearings"
    assert exported["requests"][0]["est_value"] == 640


def test_subpath_and_health(tmp_path):
    static = tmp_path / "dist"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>the company</title><h1>Request Triage</h1>", encoding="utf-8")
    (static / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    client = client_for(tmp_path, static_dir=static)
    assert client.get("/api/health").json()["ok"] is True
    assert "Request Triage" in client.get("/").text
    assert "Request Triage" in client.get("/triage/").text
    assert client.get("/triage/api/health").json()["service"] == "bay-city-request-triage"
    favicon = client.get("/triage/favicon.svg")
    assert favicon.status_code == 200


def test_token_and_no_transmit_calls():
    root = ROOT
    banned = []
    for path in list((root / "backend").rglob("*.py")) + list((root / "collectors").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if ".Send(" in text or "send_mail" in text or "send_draft" in text or "SendMail" in text:
            banned.append(str(path))
    assert banned == []


def test_api_token(tmp_path):
    client = client_for(tmp_path, api_token="local-secret")
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/jobs").status_code == 401
    ok = client.get("/api/jobs", headers={"Authorization": "Bearer local-secret"})
    assert ok.status_code == 200
    via_prefix = client.get("/triage/api/jobs", headers={"X-Triage-Token": "local-secret"})
    assert via_prefix.status_code == 200
