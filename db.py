import sqlite3
from datetime import datetime, timedelta
from contextlib import contextmanager

DB_PATH = "database.db"

# PRAGMA user_version of the file: 0/1 = created before 4.15, 2 = table renames of 4.15 applied.
SCHEMA_VERSION = 2


@contextmanager
def get_connection(db_path: str = None):
    """
    Small context-manager wrapper around sqlite3.connect() so call sites can
    write:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(...)
            conn.commit()
    instead of the open/commit/close boilerplate repeated ~28 times across
    handlers.py. Also guarantees the connection is closed even if an
    exception is raised mid-query, which several existing call sites don't
    (a raised exception between `sqlite3.connect()` and `conn.close()`
    currently leaks the connection).

    db_path defaults to None and is resolved to the CURRENT value of the
    module-level DB_PATH at call time, not at function-definition time -
    using `db_path: str = DB_PATH` as the parameter default would bind
    whatever DB_PATH held when this module was first imported, silently
    ignoring any later `db.DB_PATH = ...` / monkeypatch (exactly what every
    pytest fixture in this project does to isolate tests in a temp file).
    """
    if db_path is None:
        db_path = DB_PATH
    conn = sqlite3.connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


def init_db(db_path: str = DB_PATH):
    """
    Initializes the database schema and performs required migrations.
    Creates tables for chat settings, events, users, shares, and aliases.
    Accepts an optional db_path so tests can use an isolated temp file.
    """
    from db_schema import _create_schema, _migrate_schema, _create_indexes   # lazy: db_schema imports names from this module
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    _create_schema(cursor)
    _migrate_schema(cursor)
    _create_indexes(cursor)
    cursor.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
    conn.close()


def is_bot_locked() -> bool:
    """True if /lockbot on is currently active - the bot should ignore
    every command/callback from anyone not in OWNER_USER_IDS while this
    is set. Checked on every single incoming update (see main.py's
    early-group gate handler), so this must stay fast - a single-row
    lookup, no joins."""
    return get_setting(GLOBAL_SCOPE, LOCK_KEY) == "1"


def set_bot_locked(locked: bool):
    """/lockbot on|off. Stored as the global setting `bot.locked` in bot_settings."""
    set_setting(GLOBAL_SCOPE, LOCK_KEY, "1" if locked else "0")


def migrate_event_to_event_users(cursor, event_id: str, main_chat_id: str, going: list, not_going, counters: dict, kicked: list):
    """
    One-time migration to the unified event_users model (Variant B): the
    master hub's own participants live in event_users too
    (chat_id=main_chat_id), the same table child chats have always used -
    going_data/notgoing_data/counters_data/kicked_data stop being the
    source of truth after this runs once per event.

    Must be called by EVERY code path that touches an event's state
    before reading from event_users - not just button clicks
    (button_handler) but also /editevent's own -limit headcount check,
    which needs an accurate count even for an event nobody has clicked
    on yet since this feature was deployed.

    Uses the SAME cursor/connection the caller already has open (an
    active transaction) - never opens its own connection here.

    Detected by "does event_users already have ANY row for (event_id,
    main_chat_id)" - safe to call on every touch; an already-migrated
    event is a fast single-row SELECT, no-op.
    """
    cursor.execute(
        "SELECT 1 FROM event_users WHERE event_id = ? AND chat_id = ? LIMIT 1",
        (event_id, main_chat_id),
    )
    if cursor.fetchone() is not None:
        return  # already migrated

    kicked_usernames = set(kicked)
    migrated_usernames = set()
    for entry in going:
        m_username = entry.split(" (")[0]
        m_id = entry.split("(")[-1].rstrip(")") if "(" in entry else None
        if not m_id or not str(m_id).lstrip("-").isdigit():
            # Legacy unresolvable entry (old "(no_id_in_main_group)" marker,
            # or any bare-username-only entry with no parens at all) -
            # migrate using the username itself as a fallback identifying
            # key, matching the same convention handle_extra_player_input
            # uses going forward. Without this, these people would simply
            # vanish from event_users entirely rather than staying visible
            # (as plain, non-clickable text) and surfaceable by
            # /refreshusers' own unresolved-entry report.
            m_id = m_username
        status = "kicked" if m_username in kicked_usernames else "going"
        cursor.execute(
            "INSERT OR IGNORE INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES (?, ?, ?, ?, ?, ?)",
            (event_id, main_chat_id, m_id, m_username, status, counters.get(m_username, 0)),
        )
        migrated_usernames.add(m_username)
    for entry in not_going:
        m_username = entry.split(" (")[0]
        m_id = entry.split("(")[-1].rstrip(")") if "(" in entry else None
        if not m_id or not str(m_id).lstrip("-").isdigit():
            continue
        cursor.execute(
            "INSERT OR IGNORE INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES (?, ?, ?, ?, 'notgoing', ?)",
            (event_id, main_chat_id, m_id, m_username, counters.get(m_username, 0)),
        )
        migrated_usernames.add(m_username)
    # Guest-only entries in counters with no going/not_going status of
    # their own become 'notselected' - matches current behavior for
    # anyone freshly clicking ADD without personally declaring going.
    for c_username, c_count in counters.items():
        if c_username in migrated_usernames or c_count <= 0:
            continue
        cursor.execute(
            "SELECT user_id FROM hub_users WHERE chat_id = ? AND username = ?",
            (main_chat_id, c_username),
        )
        mg_row = cursor.fetchone()
        if not mg_row or not mg_row[0]:
            continue  # unresolvable - can't migrate without a real user_id
        cursor.execute(
            "INSERT OR IGNORE INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES (?, ?, ?, ?, 'notselected', ?)",
            (event_id, main_chat_id, mg_row[0], c_username, c_count),
        )


GROUP_ANONYMOUS_BOT_ID = 1087968824  # same constant as utils.py - duplicated
# here (not imported) to avoid a db.py <-> utils.py import cycle; covered by
# a drift-detection test to keep both values in sync.


def track_user(chat_id: str, username: str, status: str = "active",
               user_id: str = None, first_name: str = None, last_name: str = None,
               db_path: str = None):
    """
    Upserts a single user registration record within the localized chat context,
    keyed by (chat_id, user_id) - the only PERMANENT Telegram identity. username
    is stored as a display convenience only and is free to change over time
    without creating a duplicate/stale row (unlike the old (chat_id, username)
    key, which caused a real bug: once a username is abandoned and later
    reused by a completely different person, the OLD row's real-but-now-
    irrelevant user_id would get matched against the NEW person's identity).

    user_id is required - a call with no resolvable numeric id is a silent
    no-op, rather than creating a permanently-unresolvable stub row the way
    the old schema allowed. Also refuses to ever store
    GROUP_ANONYMOUS_BOT_ID (Telegram's "Remain Anonymous" pseudo-account) as
    anyone's personal tracking id - an anonymous sender's real identity is
    never revealed by a plain text message, only by a genuine button click,
    so silently accepting this pseudo-id here would create a bogus row that
    doesn't correspond to any real, individually-trackable person.

    Also stores first_name/last_name so going/notgoing lists can show a
    clickable "First Last" link (tg://user?id=...) instead of relying on
    @username, which may not exist at all.
    """
    if not username or not user_id:
        return
    if not str(user_id).lstrip("-").isdigit():
        # Not a real, resolvable Telegram id - same numeric check
        # _mention_link() uses for clickability. Silently rejecting
        # here (rather than storing it anyway) prevents ever
        # persisting a row that hub_users' whole purpose
        # (resolving a clickable mention) can't actually use.
        return
    if str(user_id) == str(GROUP_ANONYMOUS_BOT_ID):
        return
    if db_path is None:
        db_path = DB_PATH
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO hub_users (chat_id, username, user_id, status, first_name, last_name)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(chat_id, user_id) DO UPDATE
            SET username = excluded.username,
                status = excluded.status,
                first_name = COALESCE(excluded.first_name, hub_users.first_name),
                last_name = COALESCE(excluded.last_name, hub_users.last_name)
    """, (str(chat_id), username, str(user_id), status, first_name, last_name))
    conn.commit()
    conn.close()


def get_display_name(chat_id: str, user_id: str, fallback: str, db_path: str = None) -> str:
    """
    Returns "First Last" for this user_id if we have it stored (from a
    previous track_user() call with first_name/last_name), trimmed of any
    missing part - e.g. just "First" if there's no last_name on file.
    Falls back to `fallback` (typically the @username or "user<id>") if we
    have no name on file at all for this chat_id/user_id yet.
    """
    if not user_id:
        return fallback
    if db_path is None:
        db_path = DB_PATH
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT first_name, last_name FROM hub_users WHERE chat_id = ? AND user_id = ? "
        "AND first_name IS NOT NULL LIMIT 1",
        (str(chat_id), str(user_id)),
    )
    row = cursor.fetchone()
    conn.close()
    if not row:
        return fallback
    first, last = row
    full = " ".join(p for p in (first, last) if p)
    return full or fallback


def register_chat_added(chat_id: str, chat_name: str, chat_type: str, visibility: str,
                         date_bot_add: str, role: str = "MEMBER", db_path: str = None):
    """
    Called the moment the bot is added to a group/channel (see main.py's
    on_my_chat_member_update). Groups go into all_groups (default type
    'FREE'), channels go into all_channels - both are simple "the bot is
    currently present here" registries, kept separate since groups have a
    subscription/sheet-binding concept that channels don't.

    chat_type: "channel" for channels, anything else (group/supergroup)
    treated as a group.
    visibility: "public" if the chat has a public @username, "private"
    otherwise (see main.py for how this is determined).
    role: the bot's OWN status in this chat right now - "ADMIN" if added
    directly as an administrator, "MEMBER" otherwise. Kept in sync
    afterward by update_chat_role() whenever the bot is promoted/demoted
    without actually leaving.
    """
    if db_path is None:
        db_path = DB_PATH
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    if chat_type == "channel":
        cursor.execute("""
            INSERT INTO all_channels (chat_id, chat_name, visibility, date_bot_add, role)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE
                SET chat_name = excluded.chat_name,
                    visibility = excluded.visibility,
                    date_bot_add = excluded.date_bot_add,
                    role = excluded.role
        """, (str(chat_id), chat_name, visibility, date_bot_add, role))
    else:
        cursor.execute("""
            INSERT INTO all_groups (chat_id, chat_name, type, visibility, date_bot_add, role)
            VALUES (?, ?, 'FREE', ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE
                SET chat_name = excluded.chat_name,
                    visibility = excluded.visibility,
                    date_bot_add = excluded.date_bot_add,
                    role = excluded.role
        """, (str(chat_id), chat_name, visibility, date_bot_add, role))
    conn.commit()
    conn.close()


def update_chat_role(chat_id: str, role: str, db_path: str = None):
    """
    Updates the bot's own MEMBER/ADMIN role for a chat it's ALREADY
    registered in (all_groups or all_channels) - called when the bot is
    promoted/demoted without actually leaving the chat (main.py's
    on_my_chat_member_update, the "member <-> administrator" transition
    that was previously silently ignored entirely). Tries all_groups
    first, then all_channels, since the caller may not always know which
    table this chat_id lives in at the point of a role-only update; a
    no-op (0 rows affected either way) if the chat isn't registered in
    either yet.
    """
    if db_path is None:
        db_path = DB_PATH
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute("UPDATE all_groups SET role = ? WHERE chat_id = ?", (role, str(chat_id)))
    cursor.execute("UPDATE all_channels SET role = ? WHERE chat_id = ?", (role, str(chat_id)))
    conn.commit()
    conn.close()


def register_chat_removed(chat_id: str, date_bot_remove: str, db_path: str = None):
    """
    Called the moment the bot is removed from (or leaves) a group/channel.
    Moves that chat's row out of all_groups/all_channels (wherever it was)
    and appends a record to all_chats_bot_log with both the original
    date_bot_add and the new date_bot_remove - the presence registries
    only ever reflect chats the bot is CURRENTLY in, the log is the
    historical trail.
    """
    if db_path is None:
        db_path = DB_PATH
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    cursor.execute("SELECT date_bot_add FROM all_groups WHERE chat_id = ?", (str(chat_id),))
    row = cursor.fetchone()
    if row is not None:
        cursor.execute(
            "INSERT INTO all_chats_bot_log (chat_id, date_bot_add, date_bot_remove) VALUES (?, ?, ?)",
            (str(chat_id), row[0], date_bot_remove),
        )
        cursor.execute("DELETE FROM all_groups WHERE chat_id = ?", (str(chat_id),))
        conn.commit()
        conn.close()
        return

    cursor.execute("SELECT date_bot_add FROM all_channels WHERE chat_id = ?", (str(chat_id),))
    row = cursor.fetchone()
    if row is not None:
        cursor.execute(
            "INSERT INTO all_chats_bot_log (chat_id, date_bot_add, date_bot_remove) VALUES (?, ?, ?)",
            (str(chat_id), row[0], date_bot_remove),
        )
        cursor.execute("DELETE FROM all_channels WHERE chat_id = ?", (str(chat_id),))
        conn.commit()

    conn.close()


def log_command_usage(chat_id: str, user_id, command: str, command_text: str, timestamp: str, db_path: str = None):
    """
    Records one command invocation, including the full raw text as typed
    (command_text) - not just the parsed command name. Called generically
    for every command (see main.py's log_command_usage_handler), not from
    inside each command's own logic - so adding a new command automatically
    gets logged without needing to remember to add a line for it.
    """
    if db_path is None:
        db_path = DB_PATH
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO command_log (chat_id, user_id, command, command_text, timestamp) VALUES (?, ?, ?, ?, ?)",
        (str(chat_id), str(user_id) if user_id is not None else None, command, command_text, timestamp),
    )
    conn.commit()
    conn.close()


COMMAND_LOG_RETENTION_DAYS = 90      # /stats looks back 30 days at most; the rest is kept as a safety margin


def prune_command_log(days: int = COMMAND_LOG_RETENTION_DAYS, db_path: str = None, now: datetime = None) -> int:
    """Deletes command_log rows older than `days` days. -> how many rows went. The timestamps are text
    ('dd.mm.yyyy hh:mm:ss.fff'), so the comparison is made on the reordered yyyymmdd part."""
    if db_path is None:
        db_path = DB_PATH
    cutoff = ((now or datetime.now()) - timedelta(days=days)).strftime("%Y%m%d")
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.execute(
            "DELETE FROM command_log WHERE substr(timestamp, 7, 4) || substr(timestamp, 4, 2) || substr(timestamp, 1, 2) < ?",
            (cutoff,),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def get_all_features(db_path: str = None):
    """
    Returns every row of all_features as (feature_key, feature_label,
    min_tier, limit_count, description) tuples, ordered by sort_order (an
    explicit, developer-defined display order - deliberately not
    tier-then-alphabetical, since the intended order mixes tiers, e.g.
    setsub/OWNER listed before custom_sheet/PRO) - this is what
    sync_control_sheet_botconfig() mirrors to the Control Sheet's
    "BOTCONFIG" tab. limit_count is None for unlimited, or an integer cap -
    it only ever applies while a chat is AT min_tier exactly; any tier
    above min_tier is unlimited by construction (see
    get_feature_limit_for_chat()).
    """
    if db_path is None:
        db_path = DB_PATH
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT feature_key, feature_label, min_tier, limit_count, description "
        "FROM all_features "
        "ORDER BY sort_order, feature_key"
    )
    rows = cursor.fetchall()
    conn.close()
    return rows


_NO_CHANGE = object()  # sentinel distinct from None, since None is the legitimate "clear the limit" value


def update_feature_flag(feature_key: str, min_tier: str, limit_count=_NO_CHANGE, db_path: str = None):
    """
    Changes which tier a feature requires and/or its limit_count (the cap
    that applies only while a chat is AT min_tier exactly - see
    get_feature_limit_for_chat()). Plain, synchronous DB write - see
    owner.set_feature_flag() for the async wrapper that also
    re-syncs the Control Sheet's BOTCONFIG tab immediately after, which is
    the actual guarantee that BOTCONFIG never drifts out of date with this
    table. Call THROUGH that wrapper, not this function directly, unless
    you're deliberately skipping the sync (e.g. inside a bulk migration
    that syncs once at the end).

    limit_count: pass an int to set it, None to clear it (unlimited), or
    omit it entirely (the default) to leave the current value untouched -
    the caller (owner.updatefeature) decides whether a tier change
    should reset it, not this function.
    """
    if db_path is None:
        db_path = DB_PATH
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    sets = ["min_tier = ?"]
    params = [min_tier]
    if limit_count is not _NO_CHANGE:
        sets.append("limit_count = ?")
        params.append(limit_count)
    params.append(feature_key)

    cursor.execute(f"UPDATE all_features SET {', '.join(sets)} WHERE feature_key = ?", params)
    conn.commit()
    conn.close()


def get_feature_limit_for_chat(chat_id: str, feature_key: str, db_path: str = None):
    """
    Returns the limit that applies to THIS specific chat, given its own
    current tier (None = unlimited, whether because limit_count is unset
    or because the chat's tier is ABOVE the feature's min_tier - a limit
    only ever applies while a chat is exactly AT min_tier). Used by
    enforcement code that needs a live limit check (e.g. /shareevent's
    per-target cap) separately from the tier-ACCESS check that
    has_feature() already covers.

    Inlines the same PRO-detection logic as subscription.is_premium()
    rather than importing it, to avoid a circular import (subscription.py
    already imports from db.py at module level).
    """
    if db_path is None:
        db_path = DB_PATH
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    cursor.execute("SELECT type, subs_date_end FROM all_groups WHERE chat_id = ?", (str(chat_id),))
    group_row = cursor.fetchone()
    is_pro = False
    if group_row and group_row[0] == "PRO" and group_row[1]:
        try:
            is_pro = datetime.strptime(group_row[1], "%Y-%m-%d %H:%M:%S") > datetime.now()
        except ValueError:
            is_pro = False

    group_tier = "PRO" if is_pro else "FREE"
    cursor.execute("SELECT min_tier, limit_count FROM all_features WHERE feature_key = ?", (feature_key,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        return None
    min_tier, limit_count = row
    # Limit only applies at the feature's own min_tier - anything above is
    # unlimited by construction, and anything below wouldn't have access
    # at all (that's has_feature()'s job, not this function's).
    return limit_count if group_tier == min_tier else None


def get_shareevent_remaining_for_chat(chat_id: str, db_path: str = None):
    """
    shareevent's limit_count is enforced PER (hub, target) PAIR, counted
    across the hub's ENTIRE history of events (not just the currently
    active one) - event_shares has UNIQUE(event_id, chat_id), so the same
    event can never be shared to the same target twice; the limit
    instead caps how many DIFFERENT events have been shared to that same
    target over time (matches the exact enforcement query in
    handlers.shareevent). There's no single "remaining" number that's
    honestly correct for the whole hub, since different targets can be
    at different points toward the cap.

    Returns (limit, remaining) for /help's display, where `remaining` is
    the LOWEST remaining count among every target this hub has EVER
    shared anything to (i.e. the hub's most-constrained target right
    now) - or the full limit if the hub has never shared anything.

    Returns (None, None) if shareevent is unlimited for this chat's tier.
    """
    limit = get_feature_limit_for_chat(chat_id, "shareevent", db_path=db_path)
    if limit is None or limit <= 0:
        return None, None

    if db_path is None:
        db_path = DB_PATH
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT es.chat_id, COUNT(*) FROM event_shares es
        JOIN events e ON es.event_id = e.event_id
        WHERE e.chat_id = ?
        GROUP BY es.chat_id
        """,
        (str(chat_id),),
    )
    per_target_counts = cursor.fetchall()
    conn.close()

    if not per_target_counts:
        return limit, limit

    lowest_remaining = min(max(limit - count, 0) for _, count in per_target_counts)
    return limit, lowest_remaining


def headcount_from_rows(rows) -> dict:
    """
    The number an event is reported with - "TOTAL Going" in the post and the count in the Events tab: every person who
    is going PLUS every guest, whoever brought them. A guest belongs to the row that added it, and a guest is added
    independently of the sponsor's own status (someone who clicked Not Going, or who only ever added guests, keeps
    them), so guests of people who are not going count too. `rows`: (status, guests) pairs of ONE event, all chats.

    NB: the capacity check behind -limit (event_engine._current_headcount) is a DIFFERENT, narrower count - going
    people and THEIR guests only.
    """
    going = guests = guests_of_not_going = 0
    for status, count in rows:
        count = count or 0
        guests += count
        if status == "going":
            going += 1
        else:
            guests_of_not_going += count
    return {"going": going, "guests": guests, "guests_of_not_going": guests_of_not_going, "total": going + guests}


def event_headcount(event_id: str, db_path: str = None) -> dict:
    """headcount_from_rows for one event, read from event_users (all its chats)."""
    conn = sqlite3.connect(db_path or DB_PATH)
    try:
        return headcount_from_rows(conn.execute("SELECT status, guests FROM event_users WHERE event_id = ?", (str(event_id),)).fetchall())
    finally:
        conn.close()


def dedupe_waitlist(waitlist: list) -> list:
    """
    Pure function: removes duplicate PERSON entries (same user_id + chat_id,
    is_guest falsy) keeping the earliest one by timestamp - a person waiting
    twice "as themselves" in the same chat is always a bug, never legitimate
    (matches the click-time dedup already enforced going forward in
    event_engine.button_handler). GUEST-slot entries (is_guest truthy) are
    NEVER deduped here - multiple queued guest slots for the same person are
    a legitimate, intentional result of clicking Add Guest more than once.

    Used both defensively at render time (so pre-existing stale duplicate
    data - e.g. from before this dedup existed - doesn't display broken)
    and to actually clean up the stored data going forward.
    """
    person_seen = {}  # (user_id, chat_id) -> earliest entry
    guest_entries = []
    for entry in waitlist:
        if entry.get("is_guest"):
            guest_entries.append(entry)
            continue
        key = (str(entry.get("user_id")), str(entry.get("chat_id")))
        if key not in person_seen or entry.get("timestamp", "") < person_seen[key].get("timestamp", ""):
            person_seen[key] = entry
    return list(person_seen.values()) + guest_entries


# ---------------------------------------------------------------------------
# left_pending: confirmed departures waiting to be written to the Google Sheet
# ---------------------------------------------------------------------------

def queue_left_members(chat_id: str, members: list) -> None:
    """
    members: (user_id, username, first_name, last_name, left_at) tuples. INSERT OR IGNORE: if the person
    is already queued, the FIRST detection time is kept (a retry must not move their dates).
    """
    if not members:
        return
    with get_connection() as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO left_pending (chat_id, user_id, username, first_name, last_name, left_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(str(chat_id), str(u), n, f, l, t) for u, n, f, l, t in members],
        )
        conn.commit()


def get_pending_left(chat_id: str) -> list:
    """(user_id, username, first_name, last_name, left_at) for every queued departure of this chat."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT user_id, username, first_name, last_name, left_at FROM left_pending WHERE chat_id = ? "
            "ORDER BY rowid", (str(chat_id),),
        ).fetchall()


def clear_pending_left(chat_id: str, user_ids: list) -> None:
    """Drops these people from the queue once the sheet has them."""
    if not user_ids:
        return
    with get_connection() as conn:
        conn.executemany("DELETE FROM left_pending WHERE chat_id = ? AND user_id = ?",
                         [(str(chat_id), str(u)) for u in user_ids])
        conn.commit()


# bot_settings: the owner-controlled settings, one table (see the table's comment in init_db)
# ---------------------------------------------------------------------------

GLOBAL_SCOPE = "*"
LOCK_KEY = "bot.locked"      # /lockbot: "1" while the bot ignores everybody but the owners


def _now() -> str:
    return datetime.now().strftime("%d.%m.%Y %H:%M:%S.%f")[:-3]


def get_setting(scope: str, key: str, default=None):
    """The value of one setting of a scope (a hub's chat_id, or GLOBAL_SCOPE), or `default` if it was never set."""
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM bot_settings WHERE scope = ? AND key = ?", (str(scope), key)).fetchone()
    return row[0] if row else default


def set_setting(scope: str, key: str, value: str, by_user_id=None) -> None:
    """Stores one setting, remembering who changed it and when."""
    set_settings(scope, {key: value}, by_user_id)


def set_settings(scope: str, values: dict, by_user_id=None) -> None:
    """Stores several settings of one scope at once."""
    now = _now()
    with get_connection() as conn:
        for key, value in values.items():
            conn.execute(
                "INSERT OR REPLACE INTO bot_settings (scope, key, value, set_by, set_at) VALUES (?, ?, ?, ?, ?)",
                (str(scope), key, value, None if by_user_id is None else str(by_user_id), now),
            )
        conn.commit()


def scopes_with_setting(key: str, value: str) -> list:
    """Every hub where `key` is currently `value`."""
    with get_connection() as conn:
        return [str(r[0]) for r in conn.execute(
            "SELECT scope FROM bot_settings WHERE key = ? AND value = ? AND scope != ?", (key, value, GLOBAL_SCOPE)).fetchall()]


def is_reopen_active(chat_id: str) -> bool:
    return get_setting(chat_id, "reopen") == "on"


def set_reopen_mode(chat_id: str, active: bool, by_user_id=None) -> None:
    """Switches the mode for one hub, remembering who did it and when."""
    set_setting(chat_id, "reopen", "on" if active else "off", by_user_id)


def other_active_event(chat_id: str, event_id: str):
    """Name of the newest OTHER event of this hub that is still open or in verification, else None."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT name FROM events WHERE chat_id = ? AND event_id != ? AND event_status IN (0, 1) "
            "ORDER BY ROWID DESC LIMIT 1",
            (str(chat_id), str(event_id)),
        ).fetchone()
    return row[0] if row else None


REOPEN_BUTTON_LIMIT = 15   # how many of the newest closed / canceled events carry the button (each one is a post to edit)


def reopen_button_events(hub_chat_id: str) -> list:
    """
    [(event_id, message_id)] of the hub's posts that should carry the Reopen button right now: the mode is on, NO
    event of the hub is open or in verification (only one may be active at a time, so while one is, nothing can be
    reopened and no button shows), and then the newest REOPEN_BUTTON_LIMIT closed or canceled events, newest first.
    """
    if not is_reopen_active(hub_chat_id):
        return []
    with get_connection() as conn:
        if conn.execute("SELECT 1 FROM events WHERE chat_id = ? AND event_status IN (0, 1) LIMIT 1", (str(hub_chat_id),)).fetchone():
            return []
        return conn.execute(
            "SELECT event_id, message_id FROM events WHERE chat_id = ? AND event_status IN (2, -1) ORDER BY ROWID DESC LIMIT ?",
            (str(hub_chat_id), REOPEN_BUTTON_LIMIT),
        ).fetchall()


def reopen_button_offered(hub_chat_id: str, event_id: str) -> bool:
    """Should this event's hub post carry the Reopen button right now (see reopen_button_events)."""
    return any(str(eid) == str(event_id) for eid, _ in reopen_button_events(hub_chat_id))


def reopen_posts_to_refresh(hub_chat_id: str) -> list:
    """[(event_id, message_id)] - the posts whose keyboard has to be brought in line with the rule: the newest 2x
    REOPEN_BUTTON_LIMIT closed / canceled events, so a post that just slid out of the window loses its button too."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT event_id, message_id FROM events WHERE chat_id = ? AND event_status IN (2, -1) ORDER BY ROWID DESC LIMIT ?",
            (str(hub_chat_id), 2 * REOPEN_BUTTON_LIMIT),
        ).fetchall()


def get_reopened_roster(event_id: str):
    """{user_id: name} the event's final roster had when it was reopened, or None (never reopened / already logged)."""
    import json
    with get_connection() as conn:
        row = conn.execute("SELECT reopened_roster FROM events WHERE event_id = ?", (str(event_id),)).fetchone()
    if not row or not row[0]:
        return None
    try:
        data = json.loads(row[0])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def clear_reopened_roster(event_id: str) -> None:
    with get_connection() as conn:
        conn.execute("UPDATE events SET reopened_roster = NULL WHERE event_id = ?", (str(event_id),))
        conn.commit()


# hideability: native collapsible lists in a hub's event posts (see hideability.py, richtext.py)
# ---------------------------------------------------------------------------

def is_hideability_active(chat_id: str) -> bool:
    return get_setting(chat_id, "hideability") == "on"


def get_hideability_flags() -> dict:
    """{list key: "show" | "hide"} for all six lists - the owners' choices over richtext.FLAG_DEFAULTS."""
    import richtext
    flags = dict(richtext.FLAG_DEFAULTS)
    with get_connection() as conn:
        for key, value in conn.execute(
                "SELECT key, value FROM bot_settings WHERE scope = ? AND key LIKE 'hideability.%'", (GLOBAL_SCOPE,)).fetchall():
            list_key = key.split(".", 1)[1]
            if list_key in flags and value in ("show", "hide"):
                flags[list_key] = value
    return flags


def set_hideability_flags(changes: dict, by_user_id=None) -> None:
    """Stores the owners' choices ({list key: "show" | "hide"}) - one setting for every group."""
    set_settings(GLOBAL_SCOPE, {f"hideability.{k}": v for k, v in changes.items()}, by_user_id)


def active_hideability_hubs() -> list:
    """The hubs that have /hideability on."""
    return scopes_with_setting("hideability", "on")


def set_hideability_mode(chat_id: str, active: bool, by_user_id=None) -> None:
    """Switches the mode for one hub, remembering who did it and when."""
    set_setting(chat_id, "hideability", "on" if active else "off", by_user_id)
