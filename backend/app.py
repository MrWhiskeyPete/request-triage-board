"""FastAPI application. Serves the API and the built SPA at / and /triage/."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from backend import __version__
from backend.auth_gate import COOKIE_NAME, LoginLimiter, gate_enabled, install as install_auth, login_page, token_valid
from backend.config import Settings
from backend.scope import exclude_patterns, is_excluded_from_readonly
from backend.db import Database
from backend.flow import install_flow, is_flow_write
from backend.seed import import_requests
from backend.service import (
    ApiError,
    ack_trigger,
    act,
    add_note,
    add_rfq,
    add_timeline,
    complete_draft,
    create_job,
    delete_draft,
    delete_note,
    delete_rfq,
    dismiss_unmatched,
    export_requests,
    get_job,
    health,
    redact_job,
    hermes_export,
    ingest_messages,
    ingest_outlook,
    link_unmatched,
    list_drafts,
    list_jobs,
    list_unmatched,
    patch_job,
    patch_rfq,
    pending_triggers,
    queue_draft,
    request_sync,
    summary,
    sync_status,
)


def create_app(settings: Settings | None = None):
    settings = settings or Settings.from_env()
    db = Database(settings.db_path)
    if settings.requests_json and settings.requests_json.exists():
        import_requests(db, settings.requests_json)
    api = FastAPI(title="Request Triage Board", version=__version__)
    api.state.settings = settings
    api.state.db = db
    login_limiter = LoginLimiter()
    install_auth(api, settings, login_limiter)

    @api.middleware("http")
    async def guard(request: Request, call_next):
        """Normalize /triage, then enforce the optional API token."""
        path = request.scope.get("path") or "/"
        prefix = ""
        if path in {"/view", "/triage/view"}:
            return RedirectResponse(path + "/")
        if path == "/triage":
            return RedirectResponse("/triage/")
        if path.startswith("/triage/"):
            prefix += "/triage"
            path = path[len("/triage") :] or "/"
            request.scope["path"] = path
            request.scope["raw_path"] = path.encode()
        role = "admin"
        via_view = path == "/view" or path.startswith("/view/")
        if via_view:
            role = "readonly"
            prefix += "/view"
            path = path[len("/view") :] or "/"
            if not path.startswith("/"):
                path = "/" + path
            request.scope["path"] = path
            request.scope["raw_path"] = path.encode()
        request.scope["triage_prefix"] = prefix
        header_role = (request.headers.get("x-triage-role") or "").strip().lower()
        if header_role == "readonly":
            role = "readonly"
        email = (request.headers.get("cf-access-authenticated-user-email") or "").strip().lower()
        if email and not via_view and header_role != "readonly":
            if email in settings.admin_emails:
                role = "admin"
            elif email in settings.readonly_emails or (settings.admin_emails and email not in settings.admin_emails):
                role = "readonly"
        if settings.readonly:
            role = "readonly"
        request.scope["triage_role"] = role
        request.scope["triage_email"] = email or None
        gated = gate_enabled(settings)
        auth_post = request.method == "POST" and path.rstrip("/") in {"/auth/login", "/auth/logout"}
        if gated:
            authed = token_valid(settings.readonly_passcode, request.cookies.get(COOKIE_NAME))
            if not authed and not auth_post:
                if request.method in {"GET", "HEAD"} and path == "/api/health":
                    return JSONResponse({"ok": True})
                if path.startswith("/api"):
                    return JSONResponse({"detail": "Authentication required"}, status_code=401)
                if request.method not in {"GET", "HEAD", "OPTIONS"}:
                    return JSONResponse({"detail": "Read-only inside sales access"}, status_code=403)
                if request.method == "OPTIONS":
                    return JSONResponse({"ok": True})
                back_to_flow = "?next=flow" if path.rstrip("/") == "/flow" else ""
                return HTMLResponse(login_page(f"{prefix}/auth/login{back_to_flow}"))
        # The one write inside sales may make: "Done, next step" / Undo on the /flow board.
        flow_write = is_flow_write(request.method, path)
        if (
            role == "readonly"
            and request.method not in {"GET", "HEAD", "OPTIONS"}
            and not (gated and auth_post)
            and not flow_write
        ):
            return JSONResponse({"detail": "Read-only inside sales access"}, status_code=403)
        if role == "readonly" and (
            path.startswith("/api/unmatched")
            or path.startswith("/api/draft-queue")
            or path.startswith("/api/drafts")
        ):
            return JSONResponse({"detail": "Not available in read-only access"}, status_code=403)
        token = settings.api_token
        if token and path.startswith("/api") and path != "/api/health":
            header = request.headers.get("authorization") or ""
            presented = request.headers.get("x-triage-token") or ""
            if header.lower().startswith("bearer "):
                presented = header.split(" ", 1)[1]
            if presented != token:
                return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        return await call_next(request)

    @api.exception_handler(ApiError)
    async def api_error(_request: Request, exc: ApiError):
        return JSONResponse({"detail": exc.message}, status_code=exc.status)

    def filters(request: Request) -> dict:
        params = request.query_params
        def flag(name: str) -> bool:
            return params.get(name, "").lower() in {"1", "true", "yes"}

        return {
            "status": params.get("status") or None,
            "stage": params.get("stage") or None,
            "kanban_column": params.get("kanban_column") or None,
            "owner": params.get("owner") or None,
            "customer": params.get("customer") or None,
            "search": params.get("search") or None,
            "include_closed": flag("include_closed"),
            "has_draft": flag("has_draft"),
            "has_sms": flag("has_sms"),
            "needs_me": flag("needs_me"),
            "waiting_on_suppliers": flag("waiting_on_suppliers"),
        }

    def role_of(request: Request) -> str:
        return request.scope.get("triage_role") or "admin"

    def hide_other_branches(request: Request) -> bool:
        """Read-only is always the branch view. Admin can opt into that same list."""
        if role_of(request) == "readonly":
            return True
        scope = (request.query_params.get("scope") or "").strip().lower()
        return scope in {"branch", "branch_only"}

    def keep_job(job: dict) -> bool:
        return not is_excluded_from_readonly(job, settings.readonly_exclude_patterns)

    @api.get("/api/health")
    def get_health(request: Request):
        payload = health(db)
        if role_of(request) == "readonly":
            jobs = list_jobs(db, {"include_closed": True})
            payload["jobs"] = sum(1 for job in jobs if keep_job(job))
        return payload

    @api.get("/api/session")
    def get_session(request: Request):
        role = role_of(request)
        readonly = role == "readonly"
        return {
            "role": role,
            "email": request.scope.get("triage_email"),
            "can_edit": not readonly,
            "can_queue_drafts": not readonly,
            "can_trigger_sync": not readonly,
            "show_unmatched": not readonly,
            "branch_exclude_patterns": exclude_patterns(settings.readonly_exclude_patterns),
        }

    @api.get("/api/summary")
    def get_summary(request: Request):
        if hide_other_branches(request):
            return summary(db, hide=lambda job: not keep_job(job))
        return summary(db)

    @api.get("/api/jobs")
    def get_jobs(request: Request):
        jobs = list_jobs(db, filters(request))
        if hide_other_branches(request):
            jobs = [job for job in jobs if keep_job(job)]
        if role_of(request) == "readonly":
            jobs = [redact_job(job) for job in jobs]
        return {"jobs": jobs}

    @api.get("/api/jobs/{job_id}")
    def get_one(job_id: str, request: Request):
        job = get_job(db, job_id)
        if role_of(request) == "readonly" and not keep_job(job):
            return JSONResponse({"detail": "Job not found"}, status_code=404)
        if role_of(request) == "readonly":
            job = redact_job(job)
        return job

    @api.post("/api/jobs")
    async def post_job(request: Request):
        payload = await request.json()
        return create_job(db, payload, settings)

    @api.patch("/api/jobs/{job_id}")
    async def patch_one(job_id: str, request: Request):
        payload = await request.json()
        return patch_job(db, job_id, payload, settings)

    @api.post("/api/jobs/{job_id}/action")
    async def post_action(job_id: str, request: Request):
        payload = await request.json()
        return act(db, job_id, payload.get("action") or "", settings)

    @api.post("/api/jobs/{job_id}/notes")
    async def post_note(job_id: str, request: Request):
        payload = await request.json()
        return add_note(db, job_id, payload.get("body") or "")

    @api.delete("/api/jobs/{job_id}/notes/{note_id}")
    def remove_note(job_id: str, note_id: int):
        delete_note(db, job_id, note_id)
        return {"ok": True}

    @api.post("/api/jobs/{job_id}/timeline")
    async def post_timeline(job_id: str, request: Request):
        return add_timeline(db, job_id, await request.json())

    @api.post("/api/jobs/{job_id}/rfqs")
    async def post_rfq(job_id: str, request: Request):
        return add_rfq(db, job_id, await request.json())

    @api.patch("/api/rfqs/{rfq_id}")
    async def patch_one_rfq(rfq_id: int, request: Request):
        return patch_rfq(db, rfq_id, await request.json())

    @api.delete("/api/rfqs/{rfq_id}")
    def remove_rfq(rfq_id: int):
        delete_rfq(db, rfq_id)
        return {"ok": True}

    @api.post("/api/jobs/{job_id}/drafts")
    async def post_draft(job_id: str, request: Request):
        return queue_draft(db, job_id, await request.json(), settings)

    @api.get("/api/draft-queue")
    def get_drafts(status: str | None = None):
        return {"drafts": list_drafts(db, status)}

    @api.post("/api/draft-queue/{draft_id}/complete")
    async def post_complete(draft_id: int, request: Request):
        payload = {}
        if request.headers.get("content-type", "").startswith("application/json"):
            payload = await request.json()
        return complete_draft(db, draft_id, (payload or {}).get("status_note"))

    @api.delete("/api/draft-queue/{draft_id}")
    def remove_draft(draft_id: int):
        delete_draft(db, draft_id)
        return {"ok": True, "status": "cancelled"}

    @api.post("/api/ingest/outlook")
    async def post_outlook(request: Request):
        return ingest_outlook(db, await request.json(), settings)

    @api.post("/api/ingest/messages")
    async def post_messages(request: Request):
        return ingest_messages(db, await request.json(), settings)

    @api.get("/api/unmatched")
    def get_unmatched():
        return {"messages": list_unmatched(db)}

    @api.post("/api/unmatched/{event_id}/link")
    async def post_link(event_id: int, request: Request):
        payload = await request.json()
        return link_unmatched(
            db,
            event_id,
            payload.get("job_id"),
            settings,
            spawn=bool(payload.get("spawn") or payload.get("create_job")),
            spawn_payload=payload,
        )

    @api.post("/api/unmatched/{event_id}/dismiss")
    def post_dismiss(event_id: int):
        dismiss_unmatched(db, event_id)
        return {"ok": True}

    @api.get("/api/sync/status")
    def get_sync():
        return sync_status(db)

    @api.post("/api/sync/trigger")
    async def post_trigger(request: Request):
        payload = {}
        if request.headers.get("content-type", "").startswith("application/json"):
            payload = await request.json()
        return request_sync(db, (payload or {}).get("source") or "all")

    @api.get("/api/sync/pending-trigger")
    def get_pending():
        return pending_triggers(db)

    @api.post("/api/sync/ack-trigger")
    async def post_ack(request: Request):
        payload = await request.json()
        trigger_id = payload.get("id") or payload.get("trigger_id")
        if not trigger_id:
            return JSONResponse({"detail": "id is required"}, status_code=400)
        return ack_trigger(db, int(trigger_id), payload)

    @api.get("/api/export/hermes")
    def get_hermes(request: Request):
        payload = hermes_export(db, settings)
        if role_of(request) == "readonly":
            hidden = {
                job["id"]
                for job in list_jobs(db, {"include_closed": True})
                if not keep_job(job)
            }
            kept = [job for job in payload.get("jobs") or [] if job.get("id") not in hidden]
            payload = {**payload, "jobs": kept, "count": len(kept)}
        return payload

    @api.get("/api/export/requests-json")
    def get_requests_json(request: Request):
        payload = export_requests(db)
        if role_of(request) == "readonly":
            payload = {
                **payload,
                "requests": [job for job in payload.get("requests") or [] if keep_job(job)],
            }
        return payload

    def keep_for(request: Request):
        if hide_other_branches(request):
            return keep_job
        return lambda _job: True

    install_flow(api, settings, db, keep_for, role_of)

    static: Path | None = settings.static_dir
    if static and static.exists():
        assets = static / "assets"
        if assets.exists():
            api.mount("/assets", StaticFiles(directory=assets), name="assets")

        @api.get("/", include_in_schema=False)
        def spa_root():
            return FileResponse(static / "index.html")

        @api.get("/{full_path:path}", include_in_schema=False)
        def spa_fallback(full_path: str):
            if full_path.startswith("api"):
                return JSONResponse({"detail": "Not found"}, status_code=404)
            candidate = (static / full_path).resolve()
            root = static.resolve()
            if full_path and candidate.is_file() and str(candidate).startswith(str(root)):
                return FileResponse(candidate)
            index = static / "index.html"
            if index.exists():
                return FileResponse(index)
            return JSONResponse({"detail": "UI not built"}, status_code=503)

    return api


app = create_app()
