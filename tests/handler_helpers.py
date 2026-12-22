"""Shared fixtures-as-functions for the handler tests: event/user inserters and the fake Google Sheet."""

import json
import sqlite3
import asyncio
import pytest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from tests.helpers import (
    make_user, make_chat, make_message, make_bot,
    make_update, make_context, make_callback_update,
)
import handlers
import users as users_cmds
import stats
import actions_log
import event_engine
import monitors
import subscription
import owner
import aliases
import help_system
import db
import hub_resolver
import config



# ── helpers ──────────────────────────────────────────────────────────────────

def insert_event(db_path, event_id="ev1", chat_id="-100123",
                 name="Test Event", event_status=0,
                 going="[]", notgoing="[]", counters="{}",
                 event_date=None, kicked="[]"):
    conn = sqlite3.connect(db_path)
    conn.execute("""
        INSERT INTO events
            (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
             event_status, going_data, notgoing_data, counters_data, event_date, kicked_data)
        VALUES (?, ?, '1', ?, '✅', '❌', ?, ?, ?, ?, ?, ?)
    """, (event_id, chat_id, name, event_status, going, notgoing, counters, event_date, kicked))
    conn.commit()
    conn.close()


def insert_premium(db_path, chat_id="-100123", days=30):
    """Marks a hub as premium with a subs_date_end `days` in the future."""
    from datetime import datetime, timedelta
    end = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO all_groups (chat_id, type, subs_date_start, subs_date_end) VALUES (?, 'PRO', ?, ?)",
        (chat_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), end),
    )
    conn.commit()
    conn.close()


def get_event(db_path, event_id="ev1"):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM events WHERE event_id = ?", (event_id,))
    row = cursor.fetchone()
    conn.close()
    return row


def get_users(db_path, chat_id="-100123"):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT username, status FROM main_group_users WHERE chat_id = ?", (chat_id,))
    rows = cursor.fetchall()
    conn.close()
    return rows


def get_event_users(db_path, event_id="ev1", chat_id=None):
    """Variant B helper: returns event_users rows as a dict keyed by
    username, for convenient assertions. Optionally filtered by chat_id
    (pass None to get every chat's rows for this event)."""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    if chat_id is not None:
        cursor.execute(
            "SELECT username, status, guests, user_id, first_name, last_name FROM event_users WHERE event_id = ? AND chat_id = ?",
            (event_id, chat_id),
        )
    else:
        cursor.execute(
            "SELECT username, status, guests, user_id, first_name, last_name FROM event_users WHERE event_id = ?",
            (event_id,),
        )
    rows = cursor.fetchall()
    conn.close()
    return {
        r[0]: {"status": r[1], "guests": r[2], "user_id": r[3], "first_name": r[4], "last_name": r[5]}
        for r in rows
    }


def insert_event_user(db_path, event_id="ev1", chat_id="-200", user_id="1",
                       username="alice", status="going", guests=0):
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT OR REPLACE INTO event_users (event_id, chat_id, user_id, username, status, guests) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (event_id, str(chat_id), str(user_id), username, status, guests),
    )
    conn.commit()
    conn.close()


def get_event_user(db_path, event_id="ev1", chat_id="-200", user_id="1"):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT status, guests FROM event_users WHERE event_id=? AND chat_id=? AND user_id=?",
        (event_id, str(chat_id), str(user_id)),
    )
    row = cursor.fetchone()
    conn.close()
    return row


class FakeWorksheet:
    """Records every append/update call instead of touching the network."""

    def __init__(self):
        self.appended_rows = []
        self.cell_updates  = {}
        self.records       = []

    async def append_row(self, row):
        self.appended_rows.append(row)

    async def append_rows(self, rows):
        self.appended_rows.extend(rows)

    async def get_all_records(self):
        return self.records

    async def update(self, cell_range, values):
        self.cell_updates[cell_range] = values


class FakeSpreadsheet:
    def __init__(self):
        self.worksheets = {}

    async def worksheet(self, name):
        if name not in self.worksheets:
            self.worksheets[name] = FakeWorksheet()
        return self.worksheets[name]


# ── button_handler ───────────────────────────────────────────────────────────
# NOTE: nothing in the previous version of this suite actually called
# button_handler() end-to-end (TestButtonHandlerUsername only re-implemented
# one line of its logic inline). These tests call the real function.

MAIN_CHAT = "-100123"


# ---------------------------------------------------------------------------
# Waitlist / Standby (v3.24.0): the standalone /limit command's capacity
# check + Standby redirect + FIFO auto-promotion in button_handler,
# /waitlist command, and the /shareevent capacity block.
# ---------------------------------------------------------------------------

def _make_fake_button_query(callback_data, chat_id, user_id, username):
    query = MagicMock()
    query.data = callback_data
    query.message = MagicMock()
    query.message.chat_id = chat_id
    query.from_user = MagicMock()
    query.from_user.id = user_id
    query.from_user.username = username
    query.from_user.first_name = username
    query.from_user.last_name = None
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    return query
