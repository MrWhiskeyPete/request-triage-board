#!/usr/bin/env python3
"""Pete-Work collector: Classic Outlook (drafts only) and Phone Link texts.

Runs on Windows 11 with the stdlib. win32com is used when it is already
installed; otherwise Outlook is driven with PowerShell COM so Pete-Work's
ARM64 Python 3.12 needs no pip packages.

This process never transmits mail. Drafts are created with MailItem.Save only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)

# Apps that show up in the Windows notification database and are not SMS.
EXCLUDED_APPS = (
    "amazon",
    "news",
    "podcasts",
    "foxnews",
    "maps",
    "crmapprelease",
    "linkedin",
    "outlook",
    "sleepiq",
    "ubnt",
    "telegraph",
    "tweetie",
    "mobilephone",
)


def filetime_to_datetime(value: int) -> datetime:
    return FILETIME_EPOCH + timedelta(microseconds=int(value) / 10)


def filetime_to_iso(value: int) -> str:
    return filetime_to_datetime(value).astimezone(timezone.utc).isoformat()


def in_work_hours(now: datetime | None = None) -> bool:
    local = (now or datetime.now(PT)).astimezone(PT)
    return local.weekday() < 5 and 6 <= local.hour < 19


def excluded_app(*blobs: str | None) -> bool:
    haystack = " ".join(blob or "" for blob in blobs).casefold()
    return any(token in haystack for token in EXCLUDED_APPS)


def parse_toast_xml(payload: str | bytes) -> dict | None:
    """Pull sender and body out of a Windows toast XML payload."""
    if isinstance(payload, bytes):
        text = payload.decode("utf-8", errors="ignore")
    else:
        text = payload or ""
    text = text.strip()
    if not text:
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    texts = [node.text.strip() for node in root.iter() if node.tag.lower().endswith("text") and (node.text or "").strip()]
    if not texts:
        return None
    app_name = root.attrib.get("displayName") or root.attrib.get("launch") or ""
    if len(texts) == 1:
        sender, body = "", texts[0]
    else:
        sender, body = texts[0], "\n".join(texts[1:])
    return {"sender": sender, "body": body, "app_name": app_name}


def phone_link_db_path() -> Path | None:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    return Path(local) / "Microsoft" / "Windows" / "Notifications" / "wpndatabase.db"


def copy_sqlite(source: Path, directory: Path) -> Path:
    target = directory / "wpndatabase.db"
    shutil.copy2(source, target)
    for suffix in ("-wal", "-shm"):
        extra = Path(str(source) + suffix)
        if extra.exists():
            shutil.copy2(extra, Path(str(target) + suffix))
    return target


def read_phone_link(db_path: Path, *, since: datetime | None = None) -> list[dict]:
    """Read YourPhone SMS toasts. `db_path` may be a copied database."""
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT n.Id AS id, n.Payload AS payload, n.ArrivalTime AS arrival, h.PrimaryId AS app_id
            FROM Notification n
            JOIN NotificationHandler h ON n.HandlerId = h.RecordId
            WHERE h.PrimaryId LIKE 'Microsoft.YourPhone_8wekyb3d8bbwe!YourPhoneNotifications%'
            """
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    messages = []
    for row in rows:
        parsed = parse_toast_xml(row["payload"])
        if not parsed:
            continue
        if excluded_app(row["app_id"], parsed.get("app_name"), parsed.get("sender")):
            continue
        moment = filetime_to_datetime(row["arrival"])
        if since and moment < since:
            continue
        body = parsed["body"]
        direction = "out" if body.lower().startswith("you:") else "in"
        messages.append(
            {
                "external_id": f"phone_link:{row['id']}",
                "sender": parsed["sender"],
                "sender_address": parsed["sender"],
                "body": body,
                "event_ts": moment.astimezone(timezone.utc).isoformat(),
                "direction": direction,
            }
        )
    return messages


def outlook_powershell(days: int) -> str:
    """Read Inbox, Sent Items, and Drafts. The script has no transmit call."""
    return f"""
$ErrorActionPreference = 'Stop'
$outlook = New-Object -ComObject Outlook.Application
$ns = $outlook.GetNamespace('MAPI')
$cutoff = (Get-Date).AddDays(-{int(days)})
$folders = @(
  @{{ Name = 'inbox'; Folder = 6 }},
  @{{ Name = 'sent'; Folder = 5 }},
  @{{ Name = 'drafts'; Folder = 16 }}
)
$items = @()
$draftIds = @()
foreach ($entry in $folders) {{
  $folder = $ns.GetDefaultFolder($entry.Folder)
  foreach ($mail in $folder.Items) {{
    if ($mail.Class -ne 43) {{ continue }}
    if ($entry.Name -eq 'drafts') {{ $draftIds += [string]$mail.EntryID }}
    $when = $mail.ReceivedTime
    if ($entry.Name -eq 'sent' -or $entry.Name -eq 'drafts') {{ $when = $mail.SentOn }}
    if ($when -lt $cutoff) {{ continue }}
    $body = [string]$mail.Body
    if ($body.Length -gt 1200) {{ $body = $body.Substring(0, 1200) }}
    $files = @()
    foreach ($att in @($mail.Attachments)) {{
      if ($att -and $att.FileName) {{ $files += [string]$att.FileName }}
    }}
    $items += [ordered]@{{
      external_id = [string]$mail.EntryID
      conversation_id = [string]$mail.ConversationID
      subject = [string]$mail.Subject
      sender = [string]$mail.SenderName
      sender_address = [string]$mail.SenderEmailAddress
      recipients = [string]$mail.To
      to = [string]$mail.To
      cc = [string]$mail.CC
      cc_recipients = [string]$mail.CC
      body = $body
      attachments = $files
      event_ts = $when.ToUniversalTime().ToString('o')
      folder = $entry.Name
    }}
  }}
}}
[ordered]@{{
  messages = $items
  active_draft_external_ids = $draftIds
}} | ConvertTo-Json -Depth 6 -Compress
"""


def _parse_outlook_payload(data: object) -> dict:
    """Accept the snapshot object or a legacy bare message list."""
    if isinstance(data, dict) and "messages" in data:
        raw_ids = data.get("active_draft_external_ids") or []
        messages = data.get("messages") or []
        if isinstance(messages, dict):
            messages = [messages]
        return {
            "messages": list(messages),
            "active_draft_external_ids": [str(item) for item in raw_ids if item],
        }
    if isinstance(data, dict):
        return {"messages": [data], "active_draft_external_ids": None}
    if isinstance(data, list):
        return {"messages": data, "active_draft_external_ids": None}
    return {"messages": [], "active_draft_external_ids": None}


def read_outlook_snapshot(days: int = 14) -> dict:
    """Return messages plus every live Draft EntryID.

    active_draft_external_ids is None when Outlook could not be read, so a
    failed read never clears drafts that are still sitting in Outlook.
    """
    if sys.platform != "win32":
        return {"messages": [], "active_draft_external_ids": None}
    try:
        import win32com.client  # type: ignore
    except ImportError:
        win32com = None
    if win32com is not None:
        return _read_outlook_win32(win32com, days)
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", outlook_powershell(days)],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or "Outlook PowerShell reader failed")
    raw = (completed.stdout or "").strip()
    if not raw:
        return {"messages": [], "active_draft_external_ids": []}
    return _parse_outlook_payload(json.loads(raw))


def read_outlook_messages(days: int = 14) -> list[dict]:
    return read_outlook_snapshot(days)["messages"]


def _mail_record(mail, folder_name: str, moment: datetime) -> dict:
    body = str(getattr(mail, "Body", "") or "")[:1200]
    attachments = []
    try:
        for index in range(1, int(getattr(mail.Attachments, "Count", 0)) + 1):
            attachment = mail.Attachments.Item(index)
            name = str(getattr(attachment, "FileName", "") or "")
            if name:
                attachments.append({"name": name})
    except Exception:
        attachments = []
    to_line = str(getattr(mail, "To", "") or "")
    cc_line = str(getattr(mail, "CC", "") or "")
    return {
        "external_id": str(mail.EntryID),
        "conversation_id": str(getattr(mail, "ConversationID", "") or ""),
        "subject": str(getattr(mail, "Subject", "") or ""),
        "sender": str(getattr(mail, "SenderName", "") or ""),
        "sender_address": str(getattr(mail, "SenderEmailAddress", "") or ""),
        "recipients": to_line,
        "to": to_line,
        "cc": cc_line,
        "cc_recipients": cc_line,
        "body": body,
        "attachments": attachments,
        "event_ts": moment.astimezone(timezone.utc).isoformat(),
        "folder": folder_name,
    }


def _read_outlook_win32(win32com, days: int) -> dict:
    outlook = win32com.client.Dispatch("Outlook.Application")
    namespace = outlook.GetNamespace("MAPI")
    cutoff = datetime.now() - timedelta(days=days)
    folders = (("inbox", 6), ("sent", 5), ("drafts", 16))
    messages = []
    draft_ids: list[str] = []
    for name, folder_id in folders:
        folder = namespace.GetDefaultFolder(folder_id)
        for mail in folder.Items:
            if getattr(mail, "Class", None) != 43:
                continue
            entry_id = str(getattr(mail, "EntryID", "") or "")
            if name == "drafts" and entry_id:
                draft_ids.append(entry_id)
            when = mail.SentOn if name in {"sent", "drafts"} else mail.ReceivedTime
            moment = datetime.fromtimestamp(when.timestamp()) if hasattr(when, "timestamp") else cutoff
            if moment < cutoff:
                continue
            messages.append(_mail_record(mail, name, moment))
    return {"messages": messages, "active_draft_external_ids": draft_ids}


def signature_append(body: str, signature: str) -> str:
    signature = (signature or "").strip()
    if not signature:
        return body
    if signature in body:
        return body
    return f"{body.rstrip()}\r\n\r\n{signature}"


def outlook_save_draft_powershell(draft: dict) -> str:
    """Create one unsent MailItem and save it. There is no transmit step."""
    payload = json.dumps(
        {
            "to": draft.get("to_recipients") or draft.get("to") or "",
            "cc": draft.get("cc_recipients") or draft.get("cc") or "",
            "subject": draft.get("subject") or "",
            "body": draft.get("body") or "",
        }
    )
    encoded = payload.replace("'", "''")
    return f"""
$ErrorActionPreference = 'Stop'
$spec = '{encoded}' | ConvertFrom-Json
$outlook = New-Object -ComObject Outlook.Application
$mail = $outlook.CreateItem(0)
$inspector = $mail.GetInspector
$existing = [string]$mail.Body
$mail.To = [string]$spec.to
if ($spec.cc) {{ $mail.CC = [string]$spec.cc }}
$mail.Subject = [string]$spec.subject
$mail.Body = ([string]$spec.body).TrimEnd() + "`r`n`r`n" + $existing
$mail.Save()
Write-Output 'saved'
"""


def save_outlook_draft(draft: dict) -> str:
    if sys.platform != "win32":
        raise RuntimeError("Outlook drafts can only be saved on Windows")
    try:
        import win32com.client  # type: ignore
    except ImportError:
        win32com = None
    if win32com is not None:
        outlook = win32com.client.Dispatch("Outlook.Application")
        mail = outlook.CreateItem(0)
        inspector = mail.GetInspector  # noqa: F841 - loads the default signature
        existing = str(mail.Body or "")
        mail.To = draft.get("to_recipients") or draft.get("to") or ""
        cc = draft.get("cc_recipients") or draft.get("cc") or ""
        if cc:
            mail.CC = cc
        mail.Subject = draft.get("subject") or ""
        mail.Body = signature_append(draft.get("body") or "", existing)
        mail.Save()
        return "saved"
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", outlook_save_draft_powershell(draft)],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or "Outlook did not save the draft")
    return (completed.stdout or "").strip() or "saved"


class TriageClient:
    def __init__(self, base: str, token: str | None = None) -> None:
        self.base = base.rstrip("/")
        self.token = token

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")
            raise RuntimeError(f"{method} {path} failed: {exc.code} {detail}") from exc
        return json.loads(raw) if raw else {}

    def post(self, path: str, payload: dict) -> dict:
        return self._request("POST", path, payload)

    def get(self, path: str) -> dict:
        return self._request("GET", path)


def sync_once(client: TriageClient, *, days: int = 14, dry_run: bool = False, include_phone: bool = True) -> dict:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    outlook = read_outlook_snapshot(days)
    outlook_messages = outlook["messages"]
    draft_ids = outlook["active_draft_external_ids"]
    phone_messages: list[dict] = []
    db_path = phone_link_db_path()
    if include_phone and db_path and db_path.exists():
        with tempfile.TemporaryDirectory() as tmp:
            copied = copy_sqlite(db_path, Path(tmp))
            phone_messages = read_phone_link(copied, since=since)
    summary = {
        "outlook": len(outlook_messages),
        "phone_link": len(phone_messages),
        "drafts_saved": 0,
    }
    if dry_run:
        summary["dry_run"] = True
        return summary
    if outlook_messages or draft_ids is not None:
        payload = {"source": "outlook_com", "messages": outlook_messages}
        if draft_ids is not None:
            payload["reconcile_drafts"] = True
            payload["active_draft_external_ids"] = draft_ids
        summary["outlook_result"] = client.post("/api/ingest/outlook", payload)
    if phone_messages:
        summary["phone_result"] = client.post(
            "/api/ingest/messages", {"source": "phone_link", "messages": phone_messages}
        )
    pending = client.get("/api/draft-queue?status=pending")
    for draft in pending.get("drafts") or []:
        save_outlook_draft(draft)
        client.post(f"/api/draft-queue/{draft['id']}/complete", {"status_note": "Saved in Outlook Drafts. Not sent."})
        summary["drafts_saved"] += 1
    return summary


def _ack(client: TriageClient, trigger_id: int, status: str, counts: dict, error: str | None = None) -> None:
    client.post(
        "/api/sync/ack-trigger",
        {"id": trigger_id, "status": status, "counts": counts, "error": error},
    )


def run_daemon(client: TriageClient, *, days: int, dry_run: bool, poll_seconds: int = 15) -> None:
    next_regular = 0.0
    while True:
        now = time.time()
        triggered = False
        try:
            pending = client.get("/api/sync/pending-trigger").get("pending") or []
        except Exception:
            pending = []
        for trigger in pending:
            source = trigger.get("source") or "all"
            if source not in {"all", "outlook", "phone_link"}:
                continue
            triggered = True
            try:
                counts = sync_once(client, days=days, dry_run=dry_run, include_phone=source in {"all", "phone_link"})
                if not dry_run:
                    _ack(client, int(trigger["id"]), "ok", {"outlook": counts, "phone_link": counts})
            except Exception as exc:
                if not dry_run:
                    _ack(client, int(trigger["id"]), "error", {}, str(exc))
        if in_work_hours() and now >= next_regular:
            try:
                sync_once(client, days=days, dry_run=dry_run)
            except Exception as exc:
                print(f"sync failed: {exc}", file=sys.stderr)
            next_regular = now + 15 * 60
        if not triggered:
            time.sleep(poll_seconds)


def fingerprint(message: dict) -> str:
    blob = f"{message.get('event_ts')}|{message.get('sender')}|{message.get('body')}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description="Mailbox collector")
    parser.add_argument("--server", default=os.environ.get("TRIAGE_URL", "http://127.0.0.1:8770"))
    parser.add_argument("--token", default=os.environ.get("TRIAGE_API_TOKEN"))
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    client = TriageClient(args.server, args.token)
    if args.daemon and not args.once:
        run_daemon(client, days=args.days, dry_run=args.dry_run)
        return
    summary = sync_once(client, days=args.days, dry_run=args.dry_run)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
