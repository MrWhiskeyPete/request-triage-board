"""Runtime configuration. All paths and the listen address come from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _path(value: str | None) -> Path | None:
    if value is None or value.strip() == "":
        return None
    return Path(value).expanduser()


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    db_path: Path
    hermes_triage_path: Path | None
    hermes_outbox_path: Path | None
    requests_json: Path | None
    api_token: str | None
    static_dir: Path | None
    internal_domains: tuple[str, ...] = ("example.com",)
    admin_emails: frozenset[str] = field(default_factory=frozenset)
    readonly_emails: frozenset[str] = field(default_factory=frozenset)
    readonly: bool = False
    readonly_exclude_patterns: tuple[str, ...] = ()
    readonly_passcode: str = ""

    @classmethod
    def from_env(cls) -> Settings:
        hermes_home = ROOT / "data"
        default_triage = hermes_home / "triage.json" if hermes_home.exists() else ROOT / "data" / "triage.json"
        default_outbox = hermes_home / "outbox.jsonl" if hermes_home.exists() else ROOT / "data" / "outbox.jsonl"
        requests = _path(os.environ.get("REQUESTS_JSON"))
        if requests is None:
            candidate = ROOT / "data" / "requests.json"
            requests = candidate if candidate.exists() else None
        static = _path(os.environ.get("STATIC_DIR"))
        if static is None:
            dist = ROOT / "frontend" / "dist"
            static = dist if dist.exists() else None
        token = os.environ.get("TRIAGE_API_TOKEN") or None

        def emails(name: str) -> frozenset[str]:
            raw = os.environ.get(name) or ""
            return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())

        domains = tuple(
            part.strip().lower()
            for part in (os.environ.get("TRIAGE_INTERNAL_DOMAINS") or "example.com").split(",")
            if part.strip()
        )
        return cls(
            host=os.environ.get("HOST", "127.0.0.1"),
            port=int(os.environ.get("PORT", "8770")),
            db_path=_path(os.environ.get("DB_PATH")) or (ROOT / "data" / "triage.db"),
            hermes_triage_path=_path(os.environ.get("HERMES_TRIAGE_PATH")) or default_triage,
            hermes_outbox_path=_path(os.environ.get("HERMES_OUTBOX_PATH")) or default_outbox,
            requests_json=requests,
            api_token=token,
            static_dir=static,
            internal_domains=domains or ("example.com",),
            admin_emails=emails("TRIAGE_ADMIN_EMAILS"),
            readonly_emails=emails("TRIAGE_READONLY_EMAILS"),
            readonly=(os.environ.get("TRIAGE_READONLY") or "").lower() in {"1", "true", "yes"},
            readonly_exclude_patterns=tuple(
                part.strip()
                for part in (os.environ.get("TRIAGE_READONLY_EXCLUDE_PATTERNS") or "").split(",")
                if part.strip()
            ),
            readonly_passcode=(os.environ.get("TRIAGE_READONLY_PASSCODE") or "").strip(),
        )
