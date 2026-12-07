import sqlite3
from datetime import datetime, timezone

from collectors.messages_sync import apple_time_to_datetime, decode_attributed_body, read_messages
from collectors.mailbox_sync import (
    excluded_app,
    filetime_to_datetime,
    in_work_hours,
    outlook_powershell,
    outlook_save_draft_powershell,
    parse_toast_xml,
    read_phone_link,
    signature_append,
)


def test_filetime_and_work_hours():
    moment = filetime_to_datetime(133000000000000000)
    assert moment.tzinfo == timezone.utc
    assert moment.year >= 2022
    friday_morning = datetime(2026, 11, 20, 15, 0, tzinfo=timezone.utc)  # 07:00 PT
    assert in_work_hours(friday_morning) is True
    friday_night = datetime(2026, 11, 21, 6, 30, tzinfo=timezone.utc)  # 22:30 PT Friday
    assert in_work_hours(friday_night) is False
    saturday = datetime(2026, 11, 21, 18, 0, tzinfo=timezone.utc)
    assert in_work_hours(saturday) is False


def test_toast_parser_and_exclusions():
    xml = """
    <toast>
      <visual><binding template="ToastGeneric">
        <text>Customer</text>
        <text>Any ETA on the Baileigh saw parts?</text>
      </binding></visual>
    </toast>
    """
    parsed = parse_toast_xml(xml)
    assert parsed["sender"] == "Customer"
    assert "Baileigh" in parsed["body"]
    assert excluded_app("Microsoft.Outlook") is True
    assert excluded_app("Microsoft.YourPhone_8wekyb3d8bbwe!YourPhoneNotifications_abc") is False


def test_phone_link_reader_filters_apps(tmp_path):
    db_path = tmp_path / "wpndatabase.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE NotificationHandler (RecordId INTEGER PRIMARY KEY, PrimaryId TEXT)")
    conn.execute("CREATE TABLE Notification (Id INTEGER PRIMARY KEY, HandlerId INTEGER, Payload TEXT, ArrivalTime INTEGER)")
    sms_id = "Microsoft.YourPhone_8wekyb3d8bbwe!YourPhoneNotifications_sms"
    news_id = "Microsoft.YourPhone_8wekyb3d8bbwe!YourPhoneNotifications_foxnews"
    conn.execute("INSERT INTO NotificationHandler VALUES (1, ?)", (sms_id,))
    conn.execute("INSERT INTO NotificationHandler VALUES (2, ?)", (news_id,))
    payload = "<toast><visual><binding><text>Ramon</text><text>Need a ship date</text></binding></visual></toast>"
    # 2026-11-19 UTC-ish filetime is large; any recent value is fine.
    arrival = 134080000000000000
    conn.execute("INSERT INTO Notification VALUES (10, 1, ?, ?)", (payload, arrival))
    conn.execute("INSERT INTO Notification VALUES (11, 2, ?, ?)", (payload, arrival))
    conn.commit()
    conn.close()
    rows = read_phone_link(db_path)
    assert len(rows) == 1
    assert rows[0]["external_id"] == "phone_link:10"
    assert rows[0]["body"] == "Need a ship date"


def test_outlook_scripts_only_save():
    reader = outlook_powershell(14)
    writer = outlook_save_draft_powershell(
        {"to_recipients": "buyer@example.com", "subject": "Quote", "body": "Draft body"}
    )
    assert ".Save()" in writer
    assert "cc_recipients" in reader
    assert "active_draft_external_ids" in reader
    assert ".Send(" not in reader
    assert ".Send(" not in writer
    assert "CreateItem(0)" in writer
    assert signature_append("Hello", "Outside sales").endswith("Outside sales")


def test_mac_attributed_body_and_query(tmp_path):
    blob = b"streamtyped\x01NSString\x01Need the stainless flanges by Tuesday"
    assert "stainless flanges" in decode_attributed_body(blob)
    moment = apple_time_to_datetime(760_000_000_000_000_000)
    assert moment.year >= 2024
    db_path = tmp_path / "chat.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, chat_identifier TEXT, display_name TEXT);
        CREATE TABLE message (
            ROWID INTEGER PRIMARY KEY, guid TEXT, text TEXT, attributedBody BLOB,
            date INTEGER, is_from_me INTEGER, cache_has_attachments INTEGER, handle_id INTEGER
        );
        CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
        CREATE TABLE attachment (ROWID INTEGER PRIMARY KEY, filename TEXT, mime_type TEXT, transfer_name TEXT);
        CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER);
        """
    )
    conn.execute("INSERT INTO handle VALUES (1, '+1 555 0103')")
    conn.execute("INSERT INTO chat VALUES (1, 'chat1', 'Customer')")
    conn.execute(
        "INSERT INTO message VALUES (5, 'guid-5', NULL, ?, 760000000000000000, 0, 1, 1)",
        (blob,),
    )
    conn.execute("INSERT INTO chat_message_join VALUES (1, 5)")
    conn.execute("INSERT INTO attachment VALUES (1, 'photo.jpg', 'image/jpeg', 'photo.jpg')")
    conn.execute("INSERT INTO message_attachment_join VALUES (5, 1)")
    conn.commit()
    conn.close()
    messages = read_messages(db_path, since_rowid=0)
    assert messages[0]["external_id"] == "mac:guid-5"
    assert "stainless flanges" in messages[0]["body"]
    assert messages[0]["direction"] == "in"
    assert messages[0]["attachments"][0]["name"] == "photo.jpg"
