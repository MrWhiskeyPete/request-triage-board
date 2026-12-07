"""Inside sales can read the board and cannot change it."""

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import Settings
from backend.readonly_app import create_readonly_app


def _settings(tmp_path, **kwargs) -> Settings:
    return Settings(
        host="127.0.0.1",
        port=8770,
        db_path=tmp_path / "board.db",
        hermes_triage_path=tmp_path / "triage.json",
        hermes_outbox_path=tmp_path / "outbox.jsonl",
        requests_json=None,
        api_token=None,
        static_dir=None,
        admin_emails=kwargs.get("admin_emails", frozenset()),
        readonly_emails=kwargs.get("readonly_emails", frozenset()),
        readonly=kwargs.get("readonly", False),
    )


def test_session_and_view_path_are_readonly(tmp_path):
    board = TestClient(create_app(_settings(
        tmp_path,
        admin_emails=frozenset({"outside@example.com"}),
        readonly_emails=frozenset({"inside@example.com"}),
    )))
    job = board.post("/api/jobs", json={"customer": "Cedar Creek Foods", "ask": "Transmitter", "outlook_web_link": "https://outlook.office.com/mail/secret"}).json()
    board.post(
        f"/api/jobs/{job['id']}/drafts",
        json={"draft_type": "custom", "to_recipients": "a@b.com", "subject": "Secret draft", "body": "Do not share"},
    )
    admin = board.get("/api/session", headers={"Cf-Access-Authenticated-User-Email": "outside@example.com"})
    assert admin.json()["role"] == "admin"
    assert admin.json()["can_edit"] is True
    inside_user = board.get("/api/session", headers={"Cf-Access-Authenticated-User-Email": "inside@example.com"})
    assert inside_user.json()["role"] == "readonly"
    assert inside_user.json()["show_unmatched"] is False
    assert inside_user.json()["can_queue_drafts"] is False
    preview = board.get("/view/api/session")
    assert preview.json()["role"] == "readonly"
    header = board.get("/api/session", headers={"X-Triage-Role": "readonly"})
    assert header.json()["can_trigger_sync"] is False


def test_readonly_blocks_mutations_and_redacts(tmp_path):
    board = TestClient(create_app(_settings(tmp_path)))
    job = board.post("/api/jobs", json={"customer": "Harborview Works", "ask": "Clamps", "outlook_web_link": "https://outlook.office.com/mail/id"}).json()
    board.post(
        f"/api/jobs/{job['id']}/drafts",
        json={"draft_type": "custom", "to_recipients": "a@b.com", "subject": "Draft", "body": "Private"},
    )
    board.post(
        "/api/ingest/outlook",
        json={"messages": [{"external_id": "loose-1", "folder": "inbox", "subject": "Personal", "body": "Unrelated", "sender": "Friend", "sender_address": "friend@example.com"}]},
    )
    headers = {"X-Triage-Role": "readonly"}
    assert board.patch(f"/api/jobs/{job['id']}", json={"stage": "Quoted"}, headers=headers).status_code == 403
    assert board.post("/api/jobs", json={"customer": "X", "ask": "Y"}, headers=headers).status_code == 403
    assert board.post(f"/api/jobs/{job['id']}/action", json={"action": "lost"}, headers=headers).status_code == 403
    assert board.post(f"/api/jobs/{job['id']}/notes", json={"body": "nope"}, headers=headers).status_code == 403
    assert board.post(f"/api/jobs/{job['id']}/rfqs", json={"supplier_name": "Lenco"}, headers=headers).status_code == 403
    assert board.post("/api/sync/trigger", json={"source": "outlook"}, headers=headers).status_code == 403
    assert board.post("/api/ingest/outlook", json={"messages": []}, headers=headers).status_code == 403
    assert board.get("/api/unmatched", headers=headers).status_code == 403
    assert board.get("/view/api/draft-queue").status_code == 403
    detail = board.get(f"/view/api/jobs/{job['id']}").json()
    assert detail["outlook_web_link"] is None
    assert detail["draft_queue"] == []
    assert board.get(f"/api/jobs/{job['id']}").json()["outlook_web_link"].startswith("https://")
    listed = board.get("/view/api/jobs").json()["jobs"]
    assert listed[0]["outlook_web_link"] is None


def test_dedicated_readonly_app_has_no_writes(tmp_path):
    app = create_readonly_app(_settings(tmp_path, readonly=True))
    board = TestClient(app)
    assert board.get("/api/session").json()["role"] == "readonly"
    assert board.post("/api/jobs", json={"customer": "X", "ask": "Y"}).status_code == 403
    assert board.get("/api/unmatched").status_code == 403
    assert board.get("/triage/api/session").json()["can_edit"] is False
