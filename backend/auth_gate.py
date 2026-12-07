"""Optional passcode for the read-only inside-sales server.

The gate is off unless the process is read-only and TRIAGE_READONLY_PASSCODE
is set. The passcode itself stays in the environment and is never written here.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from collections import defaultdict

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

COOKIE_NAME = "triage_ro_auth"
REMEMBER_SECONDS = 30 * 86400
SESSION_SECONDS = 12 * 3600
WINDOW_SECONDS = 15 * 60
MAX_FAILURES = 10


def gate_enabled(settings) -> bool:
    return bool(getattr(settings, "readonly", False) and (getattr(settings, "readonly_passcode", "") or "").strip())


def passcode_matches(submitted: str, expected: str) -> bool:
    """Constant-time compare. Digests keep compare_digest on equal-length inputs."""
    left = hashlib.sha256((submitted or "").encode()).digest()
    right = hashlib.sha256((expected or "").encode()).digest()
    return hmac.compare_digest(left, right)


def sign_token(passcode: str, ttl: int) -> str:
    expires = int(time.time()) + ttl
    message = str(expires).encode()
    signature = hmac.new(passcode.encode(), message, hashlib.sha256).hexdigest()
    return f"{expires}.{signature}"


def token_valid(passcode: str, token: str | None) -> bool:
    if not token or "." not in token:
        return False
    expires_text, signature = token.split(".", 1)
    try:
        expires = int(expires_text)
    except ValueError:
        return False
    if expires < int(time.time()):
        return False
    expected = hmac.new(passcode.encode(), expires_text.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def request_is_secure(request: Request) -> bool:
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if forwarded:
        return forwarded == "https"
    return request.url.scheme == "https"


def client_ip(request: Request) -> str:
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if forwarded:
        return forwarded
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class LoginLimiter:
    def __init__(self) -> None:
        self._failures: dict[str, list[float]] = defaultdict(list)

    def _recent(self, ip: str) -> list[float]:
        now = time.monotonic()
        kept = [stamp for stamp in self._failures.get(ip, []) if now - stamp < WINDOW_SECONDS]
        self._failures[ip] = kept
        return kept

    def locked(self, ip: str) -> bool:
        return len(self._recent(ip)) >= MAX_FAILURES

    def record_failure(self, ip: str) -> None:
        self._recent(ip).append(time.monotonic())


def login_page(action: str, error: str = "") -> str:
    message = f'<p class="error">{error}</p>' if error else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Inside Sales Board</title>
  <style>
    :root {{
      color-scheme: light;
      --bg: #f4f6f8; --surface: #fff; --ink: #0e1525; --muted: #5c6b80;
      --line: #e3e8ee; --accent: #0f6e6b; --accent-ink: #f7fffe; --danger: #b42318;
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        color-scheme: dark;
        --bg: #0c1118; --surface: #151c27; --ink: #e8eef6; --muted: #a8b6c8;
        --line: #2c384a; --accent: #5ee0d6; --accent-ink: #062421; --danger: #fda4a4;
      }}
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100vh; display: grid; place-items: center;
      background: var(--bg); color: var(--ink);
      font: 16px/1.45 Inter, ui-sans-serif, system-ui, sans-serif;
      padding: 32px 16px;
    }}
    form {{
      width: min(100%, 400px); background: var(--surface); border: 1px solid var(--line);
      border-radius: 12px; padding: 28px 24px 24px;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04), 0 12px 32px rgba(15, 23, 42, 0.06);
    }}
    .mark {{
      width: 32px; height: 32px; border-radius: 8px; display: grid; place-items: center;
      background: var(--ink); color: var(--bg); font-size: 11px; font-weight: 650; letter-spacing: -0.03em;
    }}
    h1 {{ font-size: 20px; letter-spacing: -0.03em; line-height: 1.25; margin: 16px 0 0; font-weight: 640; }}
    p.sub {{ margin: 6px 0 20px; color: var(--muted); font-size: 13px; }}
    label.field {{ display: block; font-size: 12px; font-weight: 600; color: var(--muted); }}
    input[type="password"] {{
      width: 100%; margin-top: 6px; height: 44px; border-radius: 8px;
      border: 1px solid var(--line); background: transparent; color: var(--ink);
      padding: 0 12px; font-size: 16px;
    }}
    input[type="password"]:focus-visible {{ outline: 2px solid var(--accent); outline-offset: 2px; }}
    label.remember {{ display: flex; gap: 8px; align-items: center; margin: 16px 0; font-size: 13px; }}
    button {{
      width: 100%; height: 44px; border: 0; border-radius: 8px;
      background: var(--accent); color: var(--accent-ink); font-weight: 650; font-size: 15px;
    }}
    button:focus-visible {{ outline: 2px solid var(--accent); outline-offset: 2px; }}
    .error {{ margin: 0 0 12px; color: var(--danger); font-size: 13px; }}
  </style>
</head>
<body>
  <form method="post" action="{action}">
    <div class="mark">BC</div>
    <h1>Inside Sales Board</h1>
    <p class="sub">Enter the board passcode to open the inside-sales view.</p>
    {message}
    <label class="field">Passcode
      <input type="password" name="passcode" autocomplete="current-password" autofocus required />
    </label>
    <label class="remember">
      <input type="checkbox" name="remember" value="1" checked />
      Remember this browser for 30 days
    </label>
    <button type="submit">Enter</button>
  </form>
</body>
</html>
"""


def _apply_cookie(response, token: str, remember: bool, secure: bool):
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=REMEMBER_SECONDS if remember else None,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
    return response


def install(api: FastAPI, settings, limiter: LoginLimiter) -> None:
    @api.post("/auth/login")
    async def login(request: Request):
        if not gate_enabled(settings):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        ip = client_ip(request)
        if limiter.locked(ip):
            return JSONResponse({"detail": "Too many attempts. Try again later."}, status_code=429)
        content_type = (request.headers.get("content-type") or "").lower()
        if "application/json" in content_type:
            payload = await request.json()
            submitted = str(payload.get("passcode") or "")
            remember = payload.get("remember", True)
            remember = remember if isinstance(remember, bool) else str(remember).lower() in {"1", "true", "yes", "on"}
            wants_json = True
        else:
            form = await request.form()
            submitted = str(form.get("passcode") or "")
            remember = form.get("remember") is not None
            wants_json = False
        prefix = request.scope.get("triage_prefix") or ""
        action = f"{prefix}/auth/login"
        if not passcode_matches(submitted, settings.readonly_passcode):
            limiter.record_failure(ip)
            if limiter.locked(ip):
                return JSONResponse({"detail": "Too many attempts. Try again later."}, status_code=429)
            if wants_json:
                return JSONResponse({"detail": "Incorrect passcode"}, status_code=401)
            return HTMLResponse(login_page(action, "That passcode is not right."), status_code=401)
        remember_for = REMEMBER_SECONDS if remember else SESSION_SECONDS
        token = sign_token(settings.readonly_passcode, remember_for)
        secure = request_is_secure(request)
        if wants_json:
            response = JSONResponse({"ok": True})
        else:
            landing = prefix + "/flow" if request.query_params.get("next") == "flow" else (prefix + "/" if prefix else "/")
            response = RedirectResponse(landing, status_code=303)
        return _apply_cookie(response, token, remember, secure)

    @api.post("/auth/logout")
    async def logout(request: Request):
        if not gate_enabled(settings):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        secure = request_is_secure(request)
        prefix = request.scope.get("triage_prefix") or ""
        content_type = (request.headers.get("content-type") or "").lower()
        if "application/json" in content_type:
            response = JSONResponse({"ok": True})
        else:
            response = RedirectResponse(prefix + "/" if prefix else "/", status_code=303)
        response.delete_cookie(COOKIE_NAME, path="/", samesite="lax", secure=secure, httponly=True)
        return response
