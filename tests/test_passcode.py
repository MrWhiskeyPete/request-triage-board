"""Passcode gate for the read-only inside-sales server. No secret is stored here."""

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import Settings
from backend.readonly_app import create_readonly_app


def _settings(tmp_path, **kwargs) -> Settings:
    return Settings(
        host="127.0.0.1",
        port=8771,
        db_path=tmp_path / "board.db",
        hermes_triage_path=tmp_path / "triage.json",
        hermes_outbox_path=tmp_path / "outbox.jsonl",
        requests_json=None,
        api_token=None,
        static_dir=None,
        readonly_passcode=kwargs.get("passcode", ""),
        readonly_exclude_patterns=kwargs.get("readonly_exclude_patterns", ("excluded account",)),
    )


def test_passcode_locks_the_readonly_server_and_keeps_branch_scope(tmp_path):
    settings = _settings(tmp_path, passcode="office-door")
    admin = TestClient(create_app(settings))
    kept = admin.post("/api/jobs", json={"customer": "Cedar Creek Foods", "ask": "Transmitter"}).json()
    hidden = admin.post("/api/jobs", json={"customer": "Excluded Account", "ask": "PO ack"}).json()
    admin.post("/api/jobs", json={"customer": "Excluded Account", "ask": "Isolators", "contact_email": "buyer@excluded.example"})

    board = TestClient(create_readonly_app(settings))
    assert board.get("/api/jobs").status_code == 401
    assert board.get("/api/jobs").json()["detail"] == "Authentication required"
    health = board.get("/api/health").json()
    assert health == {"ok": True}
    assert "jobs" not in health

    page = board.get("/")
    assert page.status_code == 200
    assert "Inside Sales Board" in page.text
    assert "Remember this browser for 30 days" in page.text
    assert 'action="/auth/login"' in page.text
    assert "office-door" not in page.text
    prefixed = board.get("/triage/view/")
    assert "Inside Sales Board" in prefixed.text
    assert 'action="/triage/view/auth/login"' in prefixed.text

    wrong = board.post("/auth/login", json={"passcode": "nope", "remember": True})
    assert wrong.status_code == 401
    assert board.get("/api/jobs").status_code == 401

    good = board.post("/auth/login", json={"passcode": "office-door", "remember": True})
    assert good.status_code == 200
    cookie = good.headers["set-cookie"]
    assert "triage_ro_auth=" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Max-Age=2592000" in cookie
    assert "Secure" not in cookie

    jobs = board.get("/api/jobs?include_closed=true").json()["jobs"]
    assert {job["id"] for job in jobs} == {kept["id"]}
    assert board.get(f"/api/jobs/{hidden['id']}").status_code == 404
    assert board.post("/api/jobs", json={"customer": "X", "ask": "Y"}).status_code == 403
    assert board.patch(f"/api/jobs/{kept['id']}", json={"ask": "nope"}).status_code == 403

    https = TestClient(create_readonly_app(settings))
    secure = https.post(
        "/auth/login",
        json={"passcode": "office-door", "remember": True},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert "Secure" in secure.headers["set-cookie"]


def test_failed_passcodes_are_rate_limited(tmp_path):
    board = TestClient(create_readonly_app(_settings(tmp_path, passcode="office-door")))
    statuses = [
        board.post("/auth/login", json={"passcode": f"wrong-{n}"}).status_code
        for n in range(10)
    ]
    assert statuses[:9] == [401] * 9
    assert statuses[9] == 429
    assert board.post("/auth/login", json={"passcode": "office-door"}).status_code == 429


def test_missing_passcode_leaves_the_gate_off(tmp_path):
    settings = _settings(tmp_path, passcode="")
    admin = TestClient(create_app(settings))
    admin.post("/api/jobs", json={"customer": "Cedar Creek Foods", "ask": "Clamps"})
    board = TestClient(create_readonly_app(settings))
    assert board.get("/api/jobs").status_code == 200
    assert board.get("/api/jobs").json()["jobs"][0]["customer"] == "Cedar Creek Foods"
    health = board.get("/api/health").json()
    assert health["ok"] is True
    assert "jobs" in health
    assert board.post("/auth/login", json={"passcode": "anything"}).status_code == 403
