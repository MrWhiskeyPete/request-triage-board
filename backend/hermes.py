"""Slim triage.json export for Hermes Face.

The file is replaced atomically so a voice assistant never reads a partial write.
Nothing in this module sends mail.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")

SCHEMA_NAME = "request-triage.export"
SCHEMA_VERSION = 2


def _now() -> str:
    return datetime.now(PT).isoformat(timespec="seconds")


JOB_KEYS = (
    "id",
    "title",
    "customer",
    "contact",
    "color",
    "reason",
    "stage",
    "owner",
    "next",
    "need",
    "opened",
    "last",
    "idle",
    "stalled",
    "flags",
    "refs",
    "last_event",
    "notes",
)


def _flag_list(flags: object) -> list:
    if isinstance(flags, list):
        return [str(item) for item in flags if item]
    if isinstance(flags, dict):
        return [str(key) for key, value in flags.items() if value is True or value == 1]
    return []


def _note_texts(job: dict) -> list[str]:
    raw = job.get("hermes_notes")
    if raw is None:
        raw = job.get("notes") or []
    texts = []
    for item in raw:
        if isinstance(item, dict):
            texts.append(str(item.get("text") or item.get("body") or ""))
        else:
            texts.append(str(item))
    return [text[:300] for text in texts if text][-3:]


def build_payload(jobs: list[dict], as_of: str | None = None) -> dict:
    """Slim document Hermes Face reads. Keys match hermes_export.py."""
    slim = []
    for job in jobs:
        slim.append(
            {
                "id": job.get("id"),
                "title": job.get("ask") or "",
                "customer": job.get("customer") or "",
                "contact": job.get("contact") or "",
                "color": job.get("status") or "",
                "reason": job.get("status_reason") or "",
                "stage": job.get("stage") or "",
                "owner": job.get("owner") or "",
                "next": job.get("next_action") or "",
                "need": job.get("need_date") or "",
                "opened": job.get("opened") or "",
                "last": job.get("last_activity") or "",
                "idle": job.get("idle_business_days") if job.get("idle_business_days") is not None else 0,
                "stalled": bool(job.get("stalled")),
                "flags": _flag_list(job.get("flags")),
                "refs": job.get("refs") or [],
                "last_event": str(job.get("last_event") or "")[:200],
                "notes": _note_texts(job),
            }
        )
    return {"as_of": as_of or _now(), "count": len(slim), "jobs": slim}


def write_atomic(path: Path | None, payload: dict) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def append_outbox(path: Path | None, record: dict) -> None:
    """Mirror a draft request for Grok Bot. The record is a draft, never a send."""
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    line = dict(record)
    line["action"] = "save_outlook_draft"
    line["send"] = False
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line, ensure_ascii=False) + "\n")
