"""Simple 6-step board for Warehouse A inside sales: one narrow write only."""

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import Settings
from backend.readonly_app import create_readonly_app

H = {"X-Flow": "1"}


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
        readonly_exclude_patterns=("excluded account",),
    )


def _cols(data):
    return {c["key"]: [x["id"] for x in c["cards"]] for c in data["columns"]}


def test_flow_moves_one_step_and_undo_restores(tmp_path):
    settings = _settings(tmp_path, passcode="door")
    admin = TestClient(create_app(settings))
    job = admin.post("/api/jobs", json={"customer": "Cedar Creek Foods", "ask": "Transmitter", "last_activity": "2026-01-02"}).json()
    admin.patch(f"/api/jobs/{job['id']}", json={"last_activity": "2026-01-02"})
    job = admin.get(f"/api/jobs/{job['id']}").json()
    hidden = admin.post("/api/jobs", json={"customer": "Excluded Account", "ask": "PO ack"}).json()
    anaheim = admin.post("/api/jobs", json={"customer": "Excluded Account", "ask": "Pump"}).json()

    ro = TestClient(create_readonly_app(settings))
    assert ro.get("/api/flow").status_code == 401
    assert ro.post(f"/api/flow/jobs/{job['id']}/advance", headers=H).status_code == 401
    page = ro.get("/flow")
    assert page.status_code == 200 and 'action="/auth/login?next=flow"' in page.text
    login = ro.post("/auth/login?next=flow", data={"passcode": "door", "remember": "1"}, follow_redirects=False)
    assert login.status_code == 303 and login.headers["location"] == "/flow"

    assert "Jobs Board" in ro.get("/flow").text
    data = ro.get("/api/flow").json()
    cols = _cols(data)
    assert job["id"] in cols["request"]
    every = sum(cols.values(), [])
    assert hidden["id"] not in every and anaheim["id"] not in every
    card = data["columns"][0]["cards"][0]
    assert card["red"] is True  # idle well past 2 business days

    # Everything else is still read-only.
    assert ro.patch(f"/api/jobs/{job['id']}", json={"stage": "Quoted"}).status_code == 403
    assert ro.post(f"/api/jobs/{job['id']}/notes", json={"body": "x"}).status_code == 403
    assert ro.post(f"/api/jobs/{job['id']}/drafts", json={}).status_code == 403
    # Excluded accounts cannot be moved; header required.
    assert ro.post(f"/api/flow/jobs/{hidden['id']}/advance", headers=H).status_code == 404
    assert ro.post(f"/api/flow/jobs/{job['id']}/advance").status_code == 400

    before = admin.get(f"/api/jobs/{job['id']}").json()
    moved = ro.post(f"/api/flow/jobs/{job['id']}/advance", headers=H).json()
    assert moved["to"] == "Pricing"
    after = admin.get(f"/api/jobs/{job['id']}").json()
    assert after["stage"] == "RFQ Out"
    assert "stage" in after["manual_overrides"]["locked"]
    assert after["last_activity"] != before["last_activity"]
    assert any("Moved to Pricing by inside sales" in (e["body"] or "") for e in after["timeline_events"])

    undone = ro.post(f"/api/flow/moves/{moved['move_id']}/undo", headers=H).json()
    assert undone["back_to"] == "Request"
    restored = admin.get(f"/api/jobs/{job['id']}").json()
    assert restored["stage"] == before["stage"]
    assert restored["last_activity"] == before["last_activity"]
    assert restored["manual_overrides"] == before["manual_overrides"]
    assert not any("Moved to" in (e["body"] or "") for e in restored["timeline_events"])
    assert ro.post(f"/api/flow/moves/{moved['move_id']}/undo", headers=H).status_code == 409


def test_full_walk_through_receive_to_done(tmp_path):
    settings = _settings(tmp_path)
    admin = TestClient(create_app(settings))
    job = admin.post("/api/jobs", json={"customer": "Northfield Labs", "ask": "solenoid valves"}).json()
    seen = []
    for _ in range(6):
        seen.append(admin.post(f"/api/flow/jobs/{job['id']}/advance", headers=H).json()["to"])
    assert seen == ["Pricing", "Quoted / Follow-up", "Order Entered", "On Order", "Receive / Invoice / Ship", "Done"]
    assert admin.post(f"/api/flow/jobs/{job['id']}/advance", headers=H).status_code == 409
    data = admin.get("/api/flow").json()
    assert job["id"] in [c["id"] for c in data["done"]["cards"]]


def test_hot_flag_sorts_first_and_readonly_cannot_set_it(tmp_path):
    settings = _settings(tmp_path, passcode="door")
    admin = TestClient(create_app(settings))
    a = admin.post("/api/jobs", json={"customer": "Alpha", "ask": "Pump"}).json()
    b = admin.post("/api/jobs", json={"customer": "Bravo", "ask": "Seal"}).json()
    hot = admin.patch(f"/api/jobs/{b['id']}", json={"priority": "hot"}).json()
    assert hot["priority"] == "hot" and "priority" in hot["manual_overrides"]["locked"]
    col = admin.get("/api/flow").json()["columns"][0]
    assert col["cards"][0]["id"] == b["id"] and col["cards"][0]["hot"] is True and col["hot"] == 1
    ro = TestClient(create_readonly_app(settings))
    ro.post("/auth/login", json={"passcode": "door"})
    assert ro.get("/api/flow").json()["columns"][0]["cards"][0]["hot"] is True
    assert ro.patch(f"/api/jobs/{a['id']}", json={"priority": "hot"}).status_code == 403
    assert admin.patch(f"/api/jobs/{a['id']}", json={"priority": "bogus"}).status_code == 400
