#!/usr/bin/env python3
"""Read-only Mac Messages collector for a future Mac mini.

Reads ~/Library/Messages/chat.db (or --db), converts Apple Cocoa timestamps,
decodes attributedBody when the plain text column is empty, and posts SMS and
iMessage rows to the same /api/ingest/messages endpoint Phone Link uses.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)
DEFAULT_DB = Path.home() / "Library" / "Messages" / "chat.db"


def apple_time_to_datetime(value: int | float | None) -> datetime | None:
    if value is None:
        return None
    raw = float(value)
    # Modern macOS stores nanoseconds. Older databases store seconds.
    if abs(raw) > 10**12:
        seconds = raw / 1_000_000_000
    else:
        seconds = raw
    return APPLE_EPOCH + timedelta(seconds=seconds)


def apple_time_to_iso(value: int | float | None) -> str | None:
    moment = apple_time_to_datetime(value)
    if moment is None:
        return None
    return moment.astimezone(timezone.utc).isoformat()


def decode_attributed_body(blob: bytes | None) -> str:
    """Best-effort plain text from an NSAttributedString typedstream blob."""
    if not blob:
        return ""
    text = blob.decode("utf-8", errors="ignore")
    cleaned = re.sub(r"[^\x09\x0a\x0d\x20-\x7e]", "\n", text)
    tokens = {
        "NSString",
        "NSDictionary",
        "NSNumber",
        "NSValue",
        "NSAttributedString",
        "NSMutableAttributedString",
        "NSMutableString",
        "streamtyped",
    }
    lines = []
    for line in cleaned.splitlines():
        stripped = line.strip()
        if len(stripped) < 2 or stripped in tokens or stripped.startswith("NS"):
            continue
        lines.append(stripped)
    if not lines:
        return ""
    return max(lines, key=len)


def _open_ro(path: Path) -> sqlite3.Connection:
    uri = f"file:{path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def read_messages(db_path: Path, *, since_rowid: int = 0, limit: int = 500) -> list[dict]:
    conn = _open_ro(db_path)
    try:
        rows = conn.execute(
            """
            SELECT
                m.ROWID AS rowid,
                m.guid AS guid,
                m.text AS text,
                m.attributedBody AS attributed_body,
                m.date AS apple_date,
                m.is_from_me AS is_from_me,
                m.cache_has_attachments AS has_attachments,
                h.id AS handle,
                c.chat_identifier AS chat_identifier,
                c.display_name AS chat_name
            FROM message m
            LEFT JOIN handle h ON m.handle_id = h.ROWID
            LEFT JOIN chat_message_join cm ON cm.message_id = m.ROWID
            LEFT JOIN chat c ON c.ROWID = cm.chat_id
            WHERE m.ROWID > ?
            ORDER BY m.ROWID
            LIMIT ?
            """,
            (since_rowid, limit),
        ).fetchall()
        attachments: dict[int, list[dict]] = {}
        if rows:
            ids = [row["rowid"] for row in rows]
            placeholders = ",".join("?" for _ in ids)
            try:
                for item in conn.execute(
                    f"""
                    SELECT maj.message_id AS message_id, a.filename AS filename, a.mime_type AS mime, a.transfer_name AS name
                    FROM message_attachment_join maj
                    JOIN attachment a ON a.ROWID = maj.attachment_id
                    WHERE maj.message_id IN ({placeholders})
                    """,
                    ids,
                ):
                    attachments.setdefault(item["message_id"], []).append(
                        {"filename": item["filename"], "mime": item["mime"], "name": item["name"]}
                    )
            except sqlite3.Error:
                attachments = {}
    finally:
        conn.close()
    messages = []
    for row in rows:
        body = row["text"] or decode_attributed_body(row["attributed_body"])
        handle = row["handle"] or ""
        chat_name = row["chat_name"] or ""
        sender = "Me" if row["is_from_me"] else (chat_name or handle or "Unknown")
        messages.append(
            {
                "external_id": f"mac:{row['guid'] or row['rowid']}",
                "rowid": row["rowid"],
                "sender": sender,
                "sender_address": handle,
                "phone": handle,
                "body": body or "",
                "event_ts": apple_time_to_iso(row["apple_date"]),
                "direction": "out" if row["is_from_me"] else "in",
                "chat": row["chat_identifier"],
                "group": chat_name or None,
                "attachments": attachments.get(row["rowid"], []),
            }
        )
    return messages


def load_watermark(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        return int(json.loads(path.read_text(encoding="utf-8")).get("last_rowid") or 0)
    except (ValueError, json.JSONDecodeError):
        return 0


def save_watermark(path: Path, rowid: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"last_rowid": rowid}), encoding="utf-8")


def post_messages(server: str, messages: list[dict], token: str | None) -> dict:
    payload = json.dumps({"source": "mac_imessage", "messages": messages}).encode("utf-8")
    request = urllib.request.Request(server.rstrip("/") + "/api/ingest/messages", data=payload, method="POST")
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Messages collector")
    parser.add_argument("--db", default=os.environ.get("IMESSAGE_DB", str(DEFAULT_DB)))
    parser.add_argument("--server", default=os.environ.get("TRIAGE_URL", "http://127.0.0.1:8770"))
    parser.add_argument("--token", default=os.environ.get("TRIAGE_API_TOKEN"))
    parser.add_argument("--watermark", default=str(Path.home() / ".request-triage" / "mac_imessage_watermark.json"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--once", action="store_true", help="Read and post once (default)")
    args = parser.parse_args()
    db_path = Path(args.db)
    if not db_path.exists():
        print(f"chat.db not found at {db_path}", file=sys.stderr)
        raise SystemExit(1)
    watermark = Path(args.watermark)
    last = load_watermark(watermark)
    messages = read_messages(db_path, since_rowid=last)
    if args.dry_run:
        print(json.dumps({"count": len(messages), "last_rowid": last}, indent=2))
        return
    if messages:
        result = post_messages(args.server, messages, args.token)
        save_watermark(watermark, max(item["rowid"] for item in messages))
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps({"ingested": 0}))


if __name__ == "__main__":
    main()
