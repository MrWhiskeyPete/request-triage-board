"""Outlook ingest: draft reconciliation, teammate quotes, and stage moves."""

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import Settings


def client(tmp_path) -> TestClient:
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
        )
    )
    return TestClient(app)


def _job(client: TestClient, **extra) -> dict:
    payload = {"customer": "Excluded Account", "ask": "Need a quote on the pump", "owner": "Outside sales", "contact_email": "buyer@excluded.example"}
    payload.update(extra)
    return client.post("/api/jobs", json=payload).json()


def test_reconcile_clears_drafts_that_left_outlook(tmp_path):
    board = client(tmp_path)
    job = _job(board)
    first = board.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "draft-live",
                    "folder": "drafts",
                    "subject": "Excluded Account quote QT-1001",
                    "body": "Draft of the Excluded Account quote",
                    "sender": "Outside sales",
                    "sender_address": "outside@example.com",
                    "event_ts": "2026-11-19T15:00:00Z",
                },
                {
                    "external_id": "draft-gone",
                    "folder": "drafts",
                    "subject": "Excluded Account old draft",
                    "body": "This Excluded Account draft was deleted",
                    "sender": "Outside sales",
                    "sender_address": "outside@example.com",
                    "event_ts": "2026-11-18T15:00:00Z",
                },
            ]
        },
    ).json()
    assert first["ingested"] == 2
    assert board.get(f"/api/jobs/{job['id']}").json()["flags"]["draft_blocking"] is True
    # An incremental sync that does not send a snapshot must not clear drafts.
    board.post(
        "/api/ingest/outlook",
        json={"messages": [{"external_id": "draft-live", "folder": "drafts", "subject": "Excluded Account quote QT-1001", "body": "dup"}]},
    )
    assert board.get(f"/api/jobs/{job['id']}").json()["flags"]["draft_blocking"] is True
    cleared = board.post(
        "/api/ingest/outlook",
        json={"messages": [], "reconcile_drafts": True, "active_draft_external_ids": ["draft-live"]},
    ).json()
    assert cleared["drafts_cleared"] == 1
    still = board.get(f"/api/jobs/{job['id']}").json()
    assert still["flags"]["draft_blocking"] is True
    gone = board.post(
        "/api/ingest/outlook",
        json={"messages": [], "reconcile_drafts": True, "active_draft_external_ids": []},
    ).json()
    assert gone["drafts_cleared"] == 1
    detail = board.get(f"/api/jobs/{job['id']}").json()
    assert detail["flags"]["draft_blocking"] is False
    assert detail["has_draft"] is False


def test_sent_message_resolves_queued_draft(tmp_path):
    board = client(tmp_path)
    job = _job(board)
    draft = board.post(
        f"/api/jobs/{job['id']}/drafts",
        json={
            "draft_type": "customer_reply",
            "to_recipients": "buyer@excluded.example",
            "subject": "quote QT-1008",
            "body": "Please find our quote.",
        },
    ).json()
    board.post(f"/api/draft-queue/{draft['id']}/complete", json={"status_note": "Saved"})
    board.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "sent-1",
                    "folder": "sent",
                    "subject": "Re: quote QT-1008",
                    "body": "Excluded Account — please find our quote QT-1008 attached.",
                    "sender": "Outside sales",
                    "sender_address": "outside@example.com",
                    "recipients": "buyer@excluded.example",
                    "event_ts": "2026-11-19T18:00:00Z",
                }
            ]
        },
    )
    queued = board.get("/api/draft-queue").json()["drafts"]
    assert queued[0]["status"] == "resolved"
    detail = board.get(f"/api/jobs/{job['id']}").json()
    assert detail["stage"] == "Quoted"
    assert detail["quote_number"]
    assert any("outside sales from mail" in (event.get("body") or "") for event in detail["timeline_events"])


def test_teammate_cc_advances_quote_and_internal_mail_does_not(tmp_path):
    board = client(tmp_path)
    job = _job(board, stage="RFQ Out")
    board.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "in-1",
                    "folder": "inbox",
                    "subject": "Any update?",
                    "body": "Following up on the pump.",
                    "sender": "Buyer",
                    "sender_address": "buyer@excluded.example",
                    "recipients": "outside@example.com",
                    "event_ts": "2026-11-19T12:00:00Z",
                }
            ]
        },
    )
    assert board.get(f"/api/jobs/{job['id']}").json()["flags"]["customer_chasing_no_reply"] is True
    internal = board.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "internal-1",
                    "folder": "inbox",
                    "subject": "Quote QT-1006 for Excluded Account",
                    "body": "Please find our quote.",
                    "sender": "Kevin Ramey",
                    "sender_address": "inside@example.com",
                    "to": "outside@example.com",
                    "cc": "inside@example.com",
                    "event_ts": "2026-11-19T13:00:00Z",
                }
            ]
        },
    ).json()
    assert internal["stages_advanced"] == 0
    after_internal = board.get(f"/api/jobs/{job['id']}").json()
    assert after_internal["stage"] == "RFQ Out"
    assert after_internal["flags"]["customer_chasing_no_reply"] is True
    assert any(event["event_type"] == "email_internal" for event in after_internal["timeline_events"])
    teammate = board.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "kevin-1",
                    "folder": "inbox",
                    "subject": "Excluded Account quote",
                    "body": "Please find our quote QT 169999.",
                    "sender": "Kevin Ramey",
                    "sender_address": "inside@example.com",
                    "to": "buyer@excluded.example",
                    "cc": "outside@example.com",
                    "attachments": [{"name": "the company Quote.pdf"}],
                    "event_ts": "2026-11-19T16:00:00Z",
                }
            ]
        },
    ).json()
    assert teammate["stages_advanced"] == 1
    quoted = board.get(f"/api/jobs/{job['id']}").json()
    assert quoted["stage"] == "Quoted"
    assert quoted["kanban_column"] == "quoted"
    assert quoted["flags"].get("customer_chasing_no_reply") is not True
    sent = next(event for event in quoted["timeline_events"] if event.get("sender") == "Kevin Ramey" and event["event_type"] == "email_out")
    assert "buyer@excluded.example" in (sent.get("recipients") or "")
    assert any("Kevin Ramey" in (event.get("body") or "") for event in quoted["timeline_events"])


def test_supplier_rfq_is_not_a_customer_quote(tmp_path):
    board = client(tmp_path)
    job = _job(board, stage="New / Intake")
    result = board.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "rfq-1",
                    "folder": "sent",
                    "subject": "Excluded Account RFQ — weld lug clamps",
                    "body": "Please quote your best reseller pricing and availability and lead time for Excluded Account.",
                    "sender": "Outside sales",
                    "sender_address": "outside@example.com",
                    "recipients": "sales@vendor.example",
                    "event_ts": "2026-11-19T16:30:00Z",
                }
            ]
        },
    ).json()
    assert result["stages_advanced"] == 1
    detail = board.get(f"/api/jobs/{job['id']}").json()
    assert detail["stage"] == "RFQ Out"
    assert any("Supplier RFQ" in (event.get("body") or "") for event in detail["timeline_events"])


def test_manual_stage_lock_survives_quote_mail(tmp_path):
    board = client(tmp_path)
    job = _job(board)
    board.patch(f"/api/jobs/{job['id']}", json={"stage": "New / Intake"})
    board.post(
        "/api/ingest/outlook",
        json={
            "messages": [
                {
                    "external_id": "quote-locked",
                    "folder": "sent",
                    "subject": "Quote",
                    "body": "Please find our quote QT 42.",
                    "sender": "Outside sales",
                    "sender_address": "outside@example.com",
                    "recipients": "buyer@excluded.example",
                    "event_ts": "2026-11-19T17:00:00Z",
                }
            ]
        },
    )
    assert board.get(f"/api/jobs/{job['id']}").json()["stage"] == "New / Intake"
