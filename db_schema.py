"""
Database schema: CREATE TABLEs, the seed rows of all_features, every migration (0a1...) and the indexes.
Split out of db.py in 4.14; db.init_db() (still in db.py) calls these in order.
"""
import json
import sqlite3

from db import GLOBAL_SCOPE, LOCK_KEY, _now, migrate_event_to_event_users


def _seed_all_features(cursor):
    """
    Populates all_features with the current, actually-audited access tier
    for every gated feature in the codebase (checked against every
    is_premium()/require_premium() and OWNER_USER_IDS check as of when this
    was written - see subscription.py, aliases.py, monitors.py, handlers.py).

    INSERT OR IGNORE: only fills in rows that don't already exist, so
    re-running init_db() never clobbers a flag that's since been changed
    by hand or by a future admin command.
    """
    seed_rows = [
        ("newevent", "/newevent (create a new event)", "FREE", None,
         "Creates a new event: -gi/-goingicon and -ni/-notgoingicon set custom emoji, "
         "-d/-date sets the event date and optional time, -limit caps capacity (see event_limit)."),
        ("editevent", "/editevent (edit the active event)", "FREE", None,
         "Edits the name/date/icons/limit of the currently active event - same flags as /newevent."),
        ("deleteevent", "/deleteevent (permanently delete one event)", "OWNER", None,
         "Permanently deletes ONE event - its DB rows, its rows in the hub's Sheet (Events/Actions/EventUsers) "
         "and its Telegram posts - after a confirmation. Owner-level for now: only OWNER_USER_IDS may use "
         "it and everyone else gets silence. Open it up later with /updatefeature deleteevent -minlevel pro "
         "(or free) - no code change."),
        ("event_limit", "-limit on /newevent and /editevent (Waitlist capacity)", "PRO", None,
         "Whether a hub can cap an event's total headcount and configure Waitlist visibility "
         "with -limit N [visible|hidden|onlycount]. When gated off, the flag is rejected with "
         "a clear error instead of being silently ignored."),
        ("clickability", "-clc/-clickability flag on /newevent, /editevent, /shareevent", "PRO", None,
         "Whether names in the event post are clickable mentions (tg://user?id=...) or plain, non-linked "
         "text. When gated off, the flag is rejected with a clear error instead of being silently ignored; "
         "every event defaults to clickable (on) regardless of tier."),
        ("user_management", "User Management (/adduser, /listusers, /updateuser, /notify, /refreshusers)", "FREE", None,
         "Tracking, notifying, and syncing the roster of users for THIS group - available to every group "
         "regardless of tier. /adduser adds people manually, /listusers shows the tracked list, /updateuser "
         "marks people active/passive, /notify pings anyone who hasn't responded, /refreshusers syncs "
         "with Telegram and Google Sheets."),
        ("shareevent", "/shareevent (per target group/channel)", "FREE", 3,
         "Sharing an event to a child group/channel. limit_count caps how many distinct events can be "
         "shared to the same target - only applies while min_tier is FREE (a PRO/OWNER-gated hub is always "
         "unlimited). Change either via /updatefeature."),
        ("verification", "Verification step before closing an event", "FREE", None,
         "The review step (kick/return, +/- guest, Add Extra Member) between OPEN and CLOSED. "
         "If disabled, the OPEN-state button closes the event directly instead of entering review. "
         "Locked in per-event at creation time - changing this later never affects an event already running."),
        ("add_extra_member", "Add Extra Member button (during verification)", "FREE", None,
         "Lets an admin add someone by username during the verification step, without them having clicked Going themselves. "
         "Locked in per-event at creation time, same as verification."),
        ("dm_access", "Run commands via DM with the bot", "PRO", None,
         "Whether commands can be run in a private DM with the bot at all (sticky group selection, "
         "/switchgroup, etc.) - FREE hubs must run commands inside the actual group chat instead. "
         "/start, /help, and /switchgroup itself are never gated by this - only the actual work commands are."),
        ("setsub", "/setsub (manage subscriptions)", "OWNER", None,
         "Activate, extend, or deactivate PRO for any group. Gated on OWNER_USER_IDS, not chat admin status."),
        ("custom_sheet", "Custom Google Sheet (/setsheet)", "PRO", None,
         "Binds the hub to its own Google Sheet (Users/Events/Actions/EventUsers/UserPresenceLog tabs)."),
        ("monitoring", "Monitoring (/monitor add, remove, list)", "PRO", None,
         "Marks a child group/channel as included in /refreshusers -all."),
        ("refreshusersall", "/refreshusers -all (sync every monitored group/channel)", "PRO", None,
         "Requires monitored chats, which can only ever be configured via /monitor add (itself PRO-only) - so this is functionally inert on FREE regardless."),
        ("aliases", "Aliases (/alias add, remove, list)", "PRO", None,
         "Custom short names for child groups/channels, used with /shareevent."),
        ("owner_overview", "/allgroups, /allchannels (view everything the bot is in)", "OWNER", None,
         "Lists every group/channel the bot is in, paginated, with an optional -pro filter on /allgroups."),
        ("version", "/version (running bot version)", "OWNER", None,
         "Owner-only and DM-only. Shows the running bot version, when it started (and the uptime), and the "
         "Python / python-telegram-bot versions. Gated on OWNER_USER_IDS, not chat admin status - the tier "
         "here documents that; it does not open the command to anyone else."),
        ("stats", "/stats (event activity stats for this group)", "PRO", None,
         "Shows how many events this hub has created, how many were closed, and total/average headcount "
         "across every closed event - a quick snapshot of the bot's usage in this specific group."),
        ("who", "/who (recent Not Going changes and departures)", "PRO", None,
         "Admins: who changed to Not Going in the latest event, or who left the main group and the monitored "
         "chats, within the last N hours. Reads the Actions and UserPresenceLog tabs of the hub's Google Sheet, "
         "so it needs a bound sheet."),
        ("join_form", "Join form (/joinform, /joinlink)", "PRO", None,
         "A short form a person fills in with the bot BEFORE being let into a group or channel: the admin writes the "
         "questions (/joinform) and makes a one-time link (/joinlink <chat>); when the person has answered, the bot "
         "sends a one-time invitation to that chat. Answers are kept in the database and, with a bound sheet, in a "
         "JoinForm tab."),
        ("reopen", "/reopen (take a closed or canceled event back to open)", "OWNER", None,
         "Owner-level: /reopen on shows a Reopen button under the group's newest closed or canceled events - "
         "pressing one puts that event back to open (voting works again); /reopen off hides the buttons; "
         "/reopen <name or id> reopens any older event directly. Only one event can be open at a time, so "
         "no button shows (and none works) while another event of the group is open."),
        ("hideability", "/hideability (collapsible lists in the event posts)", "OWNER", None,
         "Owner-level: /hideability on makes the Going, Not Going, Waitlist and \"Going from ...\" lists of the group's "
         "event posts (and of the posts shared from it) collapsible with a tap - Going starts unfolded, Not Going and "
         "Waitlist folded; /hideability off brings back plain posts with nothing to fold. A list shown only as a "
         "count, hidden or empty is never collapsible."),
    ]
    seed_rows = [row[:4] + (i,) + row[4:] for i, row in enumerate(seed_rows)]  # insert sort_order before description
    cursor.executemany(
        "INSERT OR IGNORE INTO all_features "
        "(feature_key, feature_label, min_tier, limit_count, sort_order, description) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        seed_rows,
    )
    # feature_label/description are developer-owned reference text, not
    # user-configurable (unlike min_tier/limit_count, which set_feature_flag()
    # may have since changed and must never be overwritten here) - always
    # refresh them so a pre-existing database seeded before a wording/scope
    # change (e.g. refreshusersall moving out of event_lifecycle's bundle)
    # picks up the correction too, not just brand-new databases.
    cursor.executemany(
        "UPDATE all_features SET feature_label = ?, sort_order = ?, description = ? WHERE feature_key = ?",
        [(label, sort_order, desc, key) for key, label, _tier, _limit, sort_order, desc in seed_rows],
    )
    # Retire feature_keys that no longer exist in the current seed list
    # (e.g. event_lifecycle + updateuser were decomposed into
    # newevent/editevent/user_management) - without this, a pre-existing
    # database would keep the old rows around forever, orphaned and stale.
    current_keys = [row[0] for row in seed_rows]
    placeholders = ",".join("?" * len(current_keys))
    cursor.execute(
        f"DELETE FROM all_features WHERE feature_key NOT IN ({placeholders})",
        current_keys,
    )


def _create_schema(cursor):
    """Renames of old tables (they must precede the CREATEs) and every CREATE TABLE IF NOT EXISTS + seed rows."""
    # 4.15: two tables got clearer names. An existing database is renamed in place (data and indexes are kept);
    # this must run before any CREATE TABLE IF NOT EXISTS below, which would otherwise create empty new tables.
    for old, new in (("main_group_users", "hub_users"), ("sub_chats", "hub_chats"), ("monitored_chats", "hub_chats")):
        have = {r[0] for r in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if old in have and new not in have:
            cursor.execute(f"ALTER TABLE {old} RENAME TO {new}")

    # Migration: rename legacy 'chat_settings' -> 'main_chat_settings' if the
    # old table exists and the new one doesn't. This MUST run before the
    # CREATE TABLE IF NOT EXISTS below - unlike a same-named-table migration
    # (e.g. events, where "IF NOT EXISTS" naturally no-ops against the
    # pre-existing table), main_chat_settings is a NEW name, so "IF NOT
    # EXISTS" would happily create a fresh EMPTY table alongside the still-
    # existing old one, and this rename would then find "the new table
    # already exists" and skip itself, orphaning all the old data.
    #
    # sheet_name (a title, not guaranteed unique across different Google
    # accounts) becomes sheet_id (the spreadsheet's actual ID, which IS
    # globally unique) - existing values get carried over into sheet_id
    # as-is; they'll need updating to real spreadsheet IDs by whoever
    # manages each hub's binding, since a title can't be mechanically
    # converted to an ID.
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='chat_settings'")
    has_legacy_chat_settings = cursor.fetchone() is not None
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='main_chat_settings'")
    has_new_chat_settings = cursor.fetchone() is not None
    if has_legacy_chat_settings and not has_new_chat_settings:
        cursor.execute("ALTER TABLE chat_settings RENAME TO main_chat_settings")
        cursor.execute("ALTER TABLE main_chat_settings RENAME COLUMN sheet_name TO sheet_id")
        cursor.execute("ALTER TABLE main_chat_settings ADD COLUMN type TEXT DEFAULT 'FREE'")
        cursor.execute("ALTER TABLE main_chat_settings ADD COLUMN subs_date_start TEXT DEFAULT NULL")
        cursor.execute("ALTER TABLE main_chat_settings ADD COLUMN subs_date_end TEXT DEFAULT NULL")

    # Second rename: 'main_chat_settings' -> 'all_groups'. Same reasoning as
    # above - must run before CREATE TABLE IF NOT EXISTS, since 'all_groups'
    # is a brand new name that "IF NOT EXISTS" would happily create empty
    # alongside the still-existing old table.
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='main_chat_settings'")
    has_main_chat_settings = cursor.fetchone() is not None
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='all_groups'")
    has_all_groups = cursor.fetchone() is not None
    if has_main_chat_settings and not has_all_groups:
        cursor.execute("ALTER TABLE main_chat_settings RENAME TO all_groups")

    # Per-hub settings: which Google Sheet this hub writes to (by spreadsheet
    # ID, not name - names aren't guaranteed unique across different Google
    # accounts/files, only the ID is), subscription tier, subscription
    # window, whether the group is public/private, and when the bot was
    # added to it.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS all_groups (
            chat_id TEXT PRIMARY KEY,
            chat_name TEXT DEFAULT NULL,
            type TEXT DEFAULT 'FREE',
            sheet_id TEXT UNIQUE,
            sheet_name TEXT DEFAULT NULL,
            subs_date_start TEXT DEFAULT NULL,
            subs_date_end TEXT DEFAULT NULL,
            visibility TEXT DEFAULT NULL,
            date_bot_add TEXT DEFAULT NULL,
            role TEXT DEFAULT 'MEMBER'
        )
    """)

    # Every channel the bot has ever been added to (separate from
    # all_groups, since channels don't have a subscription/sheet concept
    # the same way hub groups do - this is purely a presence registry).
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS all_channels (
            chat_id TEXT PRIMARY KEY,
            chat_name TEXT DEFAULT NULL,
            visibility TEXT DEFAULT NULL,
            date_bot_add TEXT DEFAULT NULL,
            role TEXT DEFAULT 'MEMBER'
        )
    """)

    # Historical log of every group/channel the bot has ever been added to
    # and (if applicable) removed from. A row is inserted here - carrying
    # over that chat's date_bot_add - and the corresponding all_groups/
    # all_channels row is deleted, the moment the bot is removed. Kept as
    # its own append-only table (chat_id is NOT unique here - the same chat
    # could add/remove/re-add the bot multiple times over its history).
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS all_chats_bot_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT NOT NULL,
            date_bot_add TEXT DEFAULT NULL,
            date_bot_remove TEXT DEFAULT NULL
        )
    """)

    # Every command invocation, across every chat - foundation for usage
    # statistics (which groups are actually active, which commands get
    # used). Deliberately NOT tied to any specific command's own logic -
    # see main.py's generic command-logging handler, which populates this
    # for every registered command without needing per-command changes.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS command_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT NOT NULL,
            user_id TEXT DEFAULT NULL,
            command TEXT NOT NULL,
            command_text TEXT DEFAULT NULL,
            timestamp TEXT NOT NULL
        )
    """)

    # The single source of truth for what's available at each subscription
    # tier - FREE / PRO / OWNER, in that ascending order (OWNER can do
    # everything PRO can, PRO can do everything FREE can). Mirrored to the
    # Control Sheet's "BOTCONFIG" tab (see sheets.sync_control_sheet_botconfig)
    # every time this table changes - see db.set_feature_flag().
    #
    # limit_count applies ONLY to the feature's own min_tier - any tier
    # ABOVE min_tier is automatically unlimited. E.g. min_tier=FREE,
    # limit_count=3 means FREE is capped at 3, PRO/OWNER are unlimited by
    # construction (they're above FREE). There is no way to configure an
    # "inversion" (a higher tier ending up more restricted than a lower
    # one) - the model doesn't allow it, so no separate limit exists per
    # tier and no runtime warning is needed for that case anymore.
    #
    # Rename: 'feature_flags' -> 'all_features' - matches this project's
    # 'all_groups'/'all_channels' naming convention for its other
    # bot-wide registries. Must run before CREATE TABLE IF NOT EXISTS,
    # since 'all_features' is a brand new name that "IF NOT EXISTS"
    # would happily create empty alongside the still-existing old table.
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='feature_flags'")
    has_feature_flags = cursor.fetchone() is not None
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='all_features'")
    has_all_features = cursor.fetchone() is not None
    if has_feature_flags and not has_all_features:
        cursor.execute("ALTER TABLE feature_flags RENAME TO all_features")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS all_features (
            feature_key TEXT PRIMARY KEY,
            feature_label TEXT NOT NULL,
            min_tier TEXT NOT NULL DEFAULT 'FREE',
            limit_count INTEGER DEFAULT NULL,
            sort_order INTEGER DEFAULT 999,
            description TEXT DEFAULT NULL
        )
    """)
    cursor.execute("PRAGMA table_info(all_features)")
    all_features_cols = [col[1] for col in cursor.fetchall()]
    had_per_tier_limits = "limit_free" in all_features_cols
    if "limit_count" not in all_features_cols:
        cursor.execute("ALTER TABLE all_features ADD COLUMN limit_count INTEGER DEFAULT NULL")
    if "sort_order" not in all_features_cols:
        cursor.execute("ALTER TABLE all_features ADD COLUMN sort_order INTEGER DEFAULT 999")
    if had_per_tier_limits:
        # One-time migration from the old per-tier model (limit_free/
        # limit_pro/limit_admin, one owner-settable cap per tier) to the
        # new single limit_count (applies only at min_tier). Only the
        # column matching a row's CURRENT min_tier was ever the
        # functionally active one under the old model too, so carry that
        # specific value over; the other two tiers' old limits are
        # discarded (they were only ever reachable by first changing
        # min_tier to match them, at which point they'd have applied).
        # "ADMIN" is the OLD name of the top tier (renamed OWNER right below) - rows of a
        # database old enough to still have these columns carry it here.
        for tier, col in (("FREE", "limit_free"), ("PRO", "limit_pro"), ("ADMIN", "limit_admin")):
            cursor.execute(
                f"UPDATE all_features SET limit_count = {col} "
                f"WHERE min_tier = ? AND limit_count IS NULL",
                (tier,),
            )
        try:
            cursor.execute("ALTER TABLE all_features DROP COLUMN limit_free")
            cursor.execute("ALTER TABLE all_features DROP COLUMN limit_pro")
            cursor.execute("ALTER TABLE all_features DROP COLUMN limit_admin")
        except sqlite3.OperationalError:
            pass  # older SQLite without DROP COLUMN support - harmless leftover columns
    _seed_all_features(cursor)
    # The top tier used to be called "ADMIN". It is gated on OWNER_USER_IDS (WHO is asking),
    # not on anyone being a chat admin, hence OWNER. One-time and idempotent; runs after the
    # seed so a database that still has the old name is converted in place.
    cursor.execute("UPDATE all_features SET min_tier = 'OWNER' WHERE min_tier = 'ADMIN'")

    # Storage for active voting events within the system.
    # event_status: -1 canceled / 0 open / 1 verification / 2 closed
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS events (
            event_id TEXT PRIMARY KEY,
            chat_id TEXT NOT NULL,
            message_id TEXT,
            name TEXT,
            going_icon TEXT,
            notgoing_icon TEXT,
            event_status INTEGER DEFAULT 0,
            event_date TEXT DEFAULT NULL,
            feature_snapshot TEXT DEFAULT NULL,
            total_limit INTEGER DEFAULT NULL,
            waitlist_data TEXT DEFAULT '[]',
            waitlist_joined INTEGER DEFAULT 0,
            waitlist_visibility TEXT DEFAULT 'hidden',
            notgoing_visibility TEXT DEFAULT 'visible',
            clickability TEXT DEFAULT 'on',
            created_by_user_id TEXT DEFAULT NULL,
            created_date TEXT DEFAULT NULL,
            closed_date TEXT DEFAULT NULL,
            reopened_roster TEXT DEFAULT NULL
        )
    """)

    # Migration: rename legacy 'chat_users' table to 'hub_users' if a
    # bot upgrading from before this rename still has the old table (and the
    # new one doesn't exist yet) - this must run BEFORE the CREATE TABLE IF
    # NOT EXISTS below, otherwise that would create an empty hub_users
    # and silently orphan all the old data.
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='chat_users'")
    has_legacy_table = cursor.fetchone() is not None
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='hub_users'")
    has_new_table = cursor.fetchone() is not None
    if has_legacy_table and not has_new_table:
        cursor.execute("ALTER TABLE chat_users RENAME TO hub_users")

    # Main registry of known users across chat environments
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS hub_users (
            chat_id TEXT,
            username TEXT,
            user_id TEXT NOT NULL,
            status TEXT DEFAULT 'active',
            first_name TEXT DEFAULT NULL,
            last_name TEXT DEFAULT NULL,
            PRIMARY KEY (chat_id, user_id)
        )
    """)

    # Distribution index tracking where events were shared
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS event_shares (
            share_id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT,
            chat_id TEXT,
            message_id TEXT,
            share_mode TEXT,      -- '-visible', '-onlycount', or '-hidden' (main going list, i.e. -mgl)
            chat_type TEXT,       -- 'group' or 'channel'
            share_notgoing_visibility TEXT DEFAULT NULL,  -- -sngl override; NULL = inherit event's notgoing_visibility
            share_waitlist_visibility TEXT DEFAULT NULL,  -- -swl override; NULL = inherit event's waitlist_visibility
            share_clickability TEXT DEFAULT NULL,  -- -clc override; NULL = inherit event's clickability
            UNIQUE(event_id, chat_id)
        )
    """)

    # Migration: merge legacy chat_aliases + monitors into sub_groups, if
    # sub_groups doesn't exist yet and at least one of the two legacy tables
    # does. Same "must run before CREATE TABLE IF NOT EXISTS" reasoning as
    # main_chat_settings above - sub_groups is a brand new table name.
    # A chat present in BOTH legacy tables under the same owner becomes ONE
    # sub_groups row with both alias and is_monitored set, instead of two
    # disconnected facts.
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sub_groups'")
    has_sub_groups = cursor.fetchone() is not None
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='chat_aliases'")
    has_chat_aliases = cursor.fetchone() is not None
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='monitors'")
    has_monitors = cursor.fetchone() is not None

    if not has_sub_groups and (has_chat_aliases or has_monitors):
        cursor.execute("""
            CREATE TABLE sub_groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT,
                owner_chat_id TEXT DEFAULT NULL,
                alias TEXT DEFAULT NULL,
                is_monitored INTEGER DEFAULT 0,
                chat_type TEXT DEFAULT NULL,
                chat_name TEXT DEFAULT NULL,
                UNIQUE(owner_chat_id, alias),
                UNIQUE(owner_chat_id, chat_id)
            )
        """)

        if has_chat_aliases:
            cursor.execute("PRAGMA table_info(chat_aliases)")
            alias_has_owner = "owner_chat_id" in [c[1] for c in cursor.fetchall()]
            if alias_has_owner:
                cursor.execute("SELECT chat_id, alias, owner_chat_id FROM chat_aliases")
            else:
                cursor.execute("SELECT chat_id, alias, NULL FROM chat_aliases")
            for chat_id, alias, owner_chat_id in cursor.fetchall():
                cursor.execute(
                    "INSERT INTO sub_groups (chat_id, owner_chat_id, alias) VALUES (?, ?, ?)",
                    (chat_id, owner_chat_id, alias),
                )

        if has_monitors:
            cursor.execute("PRAGMA table_info(monitors)")
            monitors_has_owner = "owner_chat_id" in [c[1] for c in cursor.fetchall()]
            if monitors_has_owner:
                cursor.execute("SELECT chat_id, chat_type, chat_name, owner_chat_id FROM monitors")
            else:
                cursor.execute("SELECT chat_id, chat_type, chat_name, NULL FROM monitors")
            for chat_id, chat_type, chat_name, owner_chat_id in cursor.fetchall():
                # Match NULL-to-NULL correctly (SQL '=' never matches NULL).
                cursor.execute(
                    "UPDATE sub_groups SET is_monitored = 1, chat_type = ?, chat_name = ? "
                    "WHERE chat_id = ? AND (owner_chat_id IS ?)",
                    (chat_type, chat_name, chat_id, owner_chat_id),
                )
                if cursor.rowcount == 0:
                    cursor.execute(
                        "INSERT INTO sub_groups (chat_id, owner_chat_id, is_monitored, chat_type, chat_name) "
                        "VALUES (?, ?, 1, ?, ?)",
                        (chat_id, owner_chat_id, chat_type, chat_name),
                    )

        if has_chat_aliases:
            cursor.execute("DROP TABLE chat_aliases")
        if has_monitors:
            cursor.execute("DROP TABLE monitors")

    # Every OTHER chat a hub has a relationship with: an alias target, a
    # monitored group/channel, or both at once. Replaces the old separate
    # chat_aliases/monitors tables, which described the same underlying
    # relationship ("this hub relates to that chat") in two disconnected
    # places - a chat could be aliased in one table and monitored in the
    # other with no link between the two facts.
    #
    # owner_chat_id = the hub group that ran /alias add or /monitor add -
    # scoped per-owner, not global: UNIQUE(owner_chat_id, alias) means two
    # different hubs can both use the alias name "downtown" (pointing at two
    # entirely different chats) without colliding. UNIQUE(owner_chat_id,
    # chat_id) means one row per (hub, target chat) pair - a chat can be
    # aliased, monitored, or both, but always through the same single row.
    # Rename: 'sub_groups' -> 'hub_chats' - the old name implied "only
    # groups", but this table has always covered both groups and channels
    # (see chat_type). Must run before CREATE TABLE IF NOT EXISTS, since
    # 'hub_chats' is a brand new name that "IF NOT EXISTS" would happily
    # create empty alongside the still-existing old table.
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sub_groups'")
    has_sub_groups = cursor.fetchone() is not None
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='hub_chats'")
    has_sub_chats = cursor.fetchone() is not None
    if has_sub_groups and not has_sub_chats:
        cursor.execute("ALTER TABLE sub_groups RENAME TO hub_chats")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS hub_chats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT,
            owner_chat_id TEXT DEFAULT NULL,
            alias TEXT DEFAULT NULL,
            is_monitored INTEGER DEFAULT 0,
            chat_type TEXT DEFAULT NULL,
            chat_name TEXT DEFAULT NULL,
            UNIQUE(owner_chat_id, alias),
            UNIQUE(owner_chat_id, chat_id)
        )
    """)

    # Per-child-chat participation records (going/notgoing + guest counts)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS event_users (
            event_id TEXT,
            chat_id TEXT,
            user_id TEXT,
            username TEXT,
            first_name TEXT,
            last_name TEXT,
            status TEXT,
            guests INTEGER DEFAULT 0,
            PRIMARY KEY (event_id, chat_id, user_id)
        )
    """)


def _migrate_schema(cursor):
    """One-time, idempotent upgrades of a database written by an older version, oldest first."""
    # -2. hub_users: migrate from the old (chat_id, username)
    # primary key to (chat_id, user_id) - username is not a stable
    # Telegram identity (can be changed, and once released, reused by a
    # completely different person), which caused a real bug: a stale
    # row for a reused @username pointed to its FORMER holder's real
    # (but now no-longer-relevant) user_id, getting the CURRENT holder
    # incorrectly treated as departed by /refreshusers. user_id is the
    # only permanent identity, so it's now required (NOT NULL) - rows
    # that could never resolve one are simply not persisted at all
    # anymore, rather than lingering as permanently-stuck stubs.
    cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='hub_users'")
    _mgu_row = cursor.fetchone()
    if _mgu_row and "PRIMARY KEY (chat_id, username)" in (_mgu_row[0] or ""):
        cursor.execute("ALTER TABLE hub_users RENAME TO main_group_users_old")
        cursor.execute("PRAGMA table_info(main_group_users_old)")
        _old_cols = {c[1] for c in cursor.fetchall()}
        cursor.execute("""
            CREATE TABLE hub_users (
                chat_id TEXT,
                username TEXT,
                user_id TEXT NOT NULL,
                status TEXT DEFAULT 'active',
                first_name TEXT DEFAULT NULL,
                last_name TEXT DEFAULT NULL,
                PRIMARY KEY (chat_id, user_id)
            )
        """)
        if "user_id" in _old_cols:
            # Modern-enough old schema - has user_id (possibly NULL/non-
            # numeric for unresolved rows, which get dropped here) and
            # possibly first_name/last_name too (select as NULL literals
            # if an even-older row predates those specific columns).
            fname_expr = "first_name" if "first_name" in _old_cols else "NULL"
            lname_expr = "last_name" if "last_name" in _old_cols else "NULL"
            cursor.execute(f"""
                SELECT chat_id, username, user_id, status, {fname_expr}, {lname_expr}
                FROM main_group_users_old
                WHERE user_id IS NOT NULL AND user_id != ''
            """)
            for chat_id, username, user_id, status, first_name, last_name in cursor.fetchall():
                # SQLite has no built-in "is this a valid integer" check
                # usable in a WHERE clause without an extension, so this
                # validates in Python instead - using the SAME numeric
                # check _mention_link() itself uses (.lstrip("-").isdigit()),
                # so a row this migration considers "usable" always matches
                # what the rendering code considers clickable. A non-null,
                # non-empty but non-numeric leftover (from code even older
                # than this session's own work) is just as broken as NULL
                # for this table's purpose, and is dropped the same way.
                if not str(user_id).lstrip("-").isdigit():
                    continue
                cursor.execute("""
                    INSERT OR REPLACE INTO hub_users
                        (chat_id, username, user_id, status, first_name, last_name)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (chat_id, username, user_id, status, first_name, last_name))
        # else: an ancient schema with no user_id column at all - every row
        # there was already unresolvable by definition, nothing to carry
        # forward.
        cursor.execute("DROP TABLE main_group_users_old")

    # -1. Add any of all_groups' newer columns if still missing (covers an
    # all_groups that already existed under its current name but predates
    # one of these columns).
    cursor.execute("PRAGMA table_info(all_groups)")
    mcs_cols = [col[1] for col in cursor.fetchall()]
    if "type" not in mcs_cols:
        cursor.execute("ALTER TABLE all_groups ADD COLUMN type TEXT DEFAULT 'FREE'")
    if "subs_date_start" not in mcs_cols:
        cursor.execute("ALTER TABLE all_groups ADD COLUMN subs_date_start TEXT DEFAULT NULL")
    if "subs_date_end" not in mcs_cols:
        cursor.execute("ALTER TABLE all_groups ADD COLUMN subs_date_end TEXT DEFAULT NULL")
    if "chat_name" not in mcs_cols:
        cursor.execute("ALTER TABLE all_groups ADD COLUMN chat_name TEXT DEFAULT NULL")
    if "sheet_name" not in mcs_cols:
        cursor.execute("ALTER TABLE all_groups ADD COLUMN sheet_name TEXT DEFAULT NULL")
    if "visibility" not in mcs_cols:
        cursor.execute("ALTER TABLE all_groups ADD COLUMN visibility TEXT DEFAULT NULL")
    if "date_bot_add" not in mcs_cols:
        cursor.execute("ALTER TABLE all_groups ADD COLUMN date_bot_add TEXT DEFAULT NULL")
    if "role" not in mcs_cols:
        cursor.execute("ALTER TABLE all_groups ADD COLUMN role TEXT DEFAULT 'MEMBER'")

    # -1b. Same for all_channels - role (the bot's own MEMBER/ADMIN status
    # in that channel) is the only column that could be missing on an
    # older all_channels table (the others predate this migration entirely).
    cursor.execute("PRAGMA table_info(all_channels)")
    ac_cols = [col[1] for col in cursor.fetchall()]
    if "role" not in ac_cols:
        cursor.execute("ALTER TABLE all_channels ADD COLUMN role TEXT DEFAULT 'MEMBER'")

    # 0a2. Normalize any pre-existing lowercase 'free'/'pro' type values to
    # 'FREE'/'PRO' - covers rows written before this uppercase convention.
    cursor.execute("UPDATE all_groups SET type = 'FREE' WHERE type = 'free'")
    cursor.execute("UPDATE all_groups SET type = 'PRO' WHERE type = 'pro'")

    # 0a3. Add `command_text` to command_log if it exists from an earlier
    # version that predates it.
    cursor.execute("PRAGMA table_info(command_log)")
    command_log_cols = [col[1] for col in cursor.fetchall()]
    if "command_text" not in command_log_cols:
        cursor.execute("ALTER TABLE command_log ADD COLUMN command_text TEXT DEFAULT NULL")

    # 0a4. Add `feature_snapshot` to events if it exists from an earlier
    # version that predates it. NULL for every pre-existing event means
    # "created before this mechanism existed" - handled as "everything
    # enabled" wherever the snapshot is read, so old events keep working
    # exactly as they always did.
    cursor.execute("PRAGMA table_info(events)")
    events_cols = [col[1] for col in cursor.fetchall()]
    if "feature_snapshot" not in events_cols:
        cursor.execute("ALTER TABLE events ADD COLUMN feature_snapshot TEXT DEFAULT NULL")

    # 0a5. Add `total_limit`/`waitlist_data` to events if missing. total_limit
    # is NULL for "no cap" (matches every pre-existing event, which never had
    # a limit). waitlist_data is a JSON list of entries each carrying their
    # own chat_id/chat_name, since the waitlist is a SINGLE event-wide list
    # but must render filtered-per-chat in each post and unfiltered (with
    # "from <chat_name>") in /waitlist - see event_engine.py's rendering.
    if "total_limit" not in events_cols:
        cursor.execute("ALTER TABLE events ADD COLUMN total_limit INTEGER DEFAULT NULL")
    if "waitlist_data" not in events_cols:
        cursor.execute("ALTER TABLE events ADD COLUMN waitlist_data TEXT DEFAULT '[]'")
    if "waitlist_open" not in events_cols:
        cursor.execute("ALTER TABLE events ADD COLUMN waitlist_open INTEGER DEFAULT 0")

    # 0a6. Add `waitlist_visibility` (visible/hidden/onlycount) alongside
    # the older boolean waitlist_open. One-time migration: for
    # pre-existing rows, carry the old boolean over (1 -> visible,
    # 0 -> hidden) so nobody's setting silently resets - only genuinely
    # new rows default to 'hidden' going forward. waitlist_open itself
    # is dropped immediately after (0a6b) - it's kept alive only long
    # enough for this one backfill read.
    if "waitlist_visibility" not in events_cols:
        cursor.execute("ALTER TABLE events ADD COLUMN waitlist_visibility TEXT DEFAULT 'hidden'")
        cursor.execute("UPDATE events SET waitlist_visibility = 'visible' WHERE waitlist_open = 1")

    # 0a6b. waitlist_open itself is now fully dead (superseded by
    # waitlist_visibility above, which every existing row was just
    # backfilled from) - drop it outright rather than leaving an unused
    # column around forever. Re-checks PRAGMA table_info fresh (not the
    # events_cols snapshot from before 0a5/0a6 may have run) since this
    # must correctly no-op on a database that's already had it dropped
    # by an earlier run of this same migration.
    cursor.execute("PRAGMA table_info(events)")
    if "waitlist_open" in [col[1] for col in cursor.fetchall()]:
        cursor.execute("ALTER TABLE events DROP COLUMN waitlist_open")

    # 0a7. Add `created_by_user_id` - lets the event's own creator close it,
    # not just group admins (previously ANY member could create an event
    # via /newevent with zero admin check, but only a group admin could
    # ever close one - a non-admin creator had no way to close their own
    # event). Pre-existing events simply get NULL (unknown creator), which
    # is safe: NULL never matches a real user_id, so old events keep the
    # exact same admin-only close behavior they always had.
    if "created_by_user_id" not in events_cols:
        cursor.execute("ALTER TABLE events ADD COLUMN created_by_user_id TEXT DEFAULT NULL")

    # 0a8. Add `notgoing_visibility` (-ngl/-notgoinglist flag on
    # /newevent, /editevent). The Not Going list was ALWAYS shown
    # unconditionally before this flag existed, so pre-existing rows
    # get 'visible' explicitly (not the new-row default of 'visible' by
    # coincidence - this is deliberate: if the column default is ever
    # changed later, old events must still behave exactly as before).
    if "notgoing_visibility" not in events_cols:
        cursor.execute("ALTER TABLE events ADD COLUMN notgoing_visibility TEXT DEFAULT 'visible'")
        cursor.execute("UPDATE events SET notgoing_visibility = 'visible' WHERE notgoing_visibility IS NULL")

    # 0a9b. Add `clickability` (-clc/-clickability flag on /newevent,
    # /editevent, /shareevent) - default 'on' since every name has always
    # been a clickable mention before this flag existed, so pre-existing
    # rows get 'on' explicitly.
    if "clickability" not in events_cols:
        cursor.execute("ALTER TABLE events ADD COLUMN clickability TEXT DEFAULT 'on'")
        cursor.execute("UPDATE events SET clickability = 'on' WHERE clickability IS NULL")

    # 0a9c. Add `reopened_roster` - set by /reopen to the final roster the event had when it was closed ({user_id:
    # name} as JSON), read and cleared by the next Save & Close to log who was added / removed in between.
    if "reopened_roster" not in events_cols:
        cursor.execute("ALTER TABLE events ADD COLUMN reopened_roster TEXT DEFAULT NULL")

    # 0a9. Add event_shares' per-share notgoing/waitlist visibility
    # override columns (-sngl/-swl flags on /shareevent) - pre-existing
    # shares get NULL, meaning "inherit the event's own setting",
    # matching their exact prior behavior (there was no per-share
    # override before these flags existed).
    cursor.execute("PRAGMA table_info(event_shares)")
    event_shares_cols = [row[1] for row in cursor.fetchall()]
    if "share_notgoing_visibility" not in event_shares_cols:
        cursor.execute("ALTER TABLE event_shares ADD COLUMN share_notgoing_visibility TEXT DEFAULT NULL")
    if "share_waitlist_visibility" not in event_shares_cols:
        cursor.execute("ALTER TABLE event_shares ADD COLUMN share_waitlist_visibility TEXT DEFAULT NULL")
    if "share_clickability" not in event_shares_cols:
        cursor.execute("ALTER TABLE event_shares ADD COLUMN share_clickability TEXT DEFAULT NULL")

    # 0a10. Rename all_chats_bot_log's date_bot_removed -> date_bot_remove
    # for pre-existing DBs (matching the fresh-table CREATE statement
    # above, which already uses the new name).
    cursor.execute("PRAGMA table_info(all_chats_bot_log)")
    bot_log_cols = [row[1] for row in cursor.fetchall()]
    if "date_bot_removed" in bot_log_cols and "date_bot_remove" not in bot_log_cols:
        cursor.execute("ALTER TABLE all_chats_bot_log RENAME COLUMN date_bot_removed TO date_bot_remove")

    # 0b. Add `chat_type`/`chat_name` to hub_chats if it exists from an
    # earlier version of this same migration that predates them.
    cursor.execute("PRAGMA table_info(hub_chats)")
    sg_cols = [c[1] for c in cursor.fetchall()]
    if "chat_type" not in sg_cols:
        cursor.execute("ALTER TABLE hub_chats ADD COLUMN chat_type TEXT DEFAULT NULL")
    if "chat_name" not in sg_cols:
        cursor.execute("ALTER TABLE hub_chats ADD COLUMN chat_name TEXT DEFAULT NULL")

    # 1. Add `status` column to hub_users if missing (old schema)
    cursor.execute("PRAGMA table_info(hub_users)")
    main_group_users_cols = [col[1] for col in cursor.fetchall()]
    if "status" not in main_group_users_cols:
        cursor.execute("ALTER TABLE hub_users ADD COLUMN status TEXT DEFAULT 'active'")

    # 2. Add `user_id` column to hub_users if missing
    if "user_id" not in main_group_users_cols:
        cursor.execute("ALTER TABLE hub_users ADD COLUMN user_id TEXT DEFAULT NULL")

    # 2b. Add `first_name`/`last_name` columns to hub_users if missing
    if "first_name" not in main_group_users_cols:
        cursor.execute("ALTER TABLE hub_users ADD COLUMN first_name TEXT DEFAULT NULL")
    if "last_name" not in main_group_users_cols:
        cursor.execute("ALTER TABLE hub_users ADD COLUMN last_name TEXT DEFAULT NULL")

    # 3. Add `event_date` column to events if missing
    cursor.execute("PRAGMA table_info(events)")
    events_cols = [col[1] for col in cursor.fetchall()]
    if "event_date" not in events_cols:
        cursor.execute("ALTER TABLE events ADD COLUMN event_date TEXT DEFAULT NULL")

    # 3c. Add `kicked_data` column to events if missing (tracks master-hub
    # users who were Kicked during verification, so the Return button still
    # shows even when they have 0 guests left - previously such a person
    # vanished from the keyboard entirely once kicked, since they were
    # neither in the going list nor the guest counters.)
    if "kicked_data" not in events_cols:
        cursor.execute("ALTER TABLE events ADD COLUMN kicked_data TEXT DEFAULT '[]'")

    # 3d. Rebuild events if it still has the old separate is_open/is_cancelled
    # columns instead of the unified event_status - SQLite can't merge two
    # columns into one via ALTER TABLE, so this requires a full table
    # rebuild, translating values as it copies:
    #   is_cancelled=1        -> event_status = -1
    #   is_open=1 (open)      -> event_status = 0
    #   is_open=2 (verify)    -> event_status = 1
    #   is_open=0 (closed)    -> event_status = 2
    if "is_open" in events_cols:
        has_is_cancelled = "is_cancelled" in events_cols
        cursor.execute("ALTER TABLE events RENAME TO events_legacy")
        cursor.execute("""
            CREATE TABLE events (
                event_id TEXT PRIMARY KEY,
                chat_id TEXT,
                message_id TEXT,
                name TEXT,
                going_icon TEXT,
                notgoing_icon TEXT,
                event_status INTEGER DEFAULT 0,
                going_data TEXT,
                notgoing_data TEXT,
                counters_data TEXT,
                event_date TEXT DEFAULT NULL,
                kicked_data TEXT DEFAULT '[]'
            )
        """)
        is_cancelled_expr = "is_cancelled" if has_is_cancelled else "0"
        cursor.execute(f"""
            INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
                                 event_status, going_data, notgoing_data, counters_data, event_date, kicked_data)
            SELECT event_id, chat_id, message_id, name, going_icon, notgoing_icon,
                   CASE
                       WHEN {is_cancelled_expr} = 1 THEN -1
                       WHEN is_open = 1 THEN 0
                       WHEN is_open = 2 THEN 1
                       WHEN is_open = 0 THEN 2
                       ELSE 0
                   END,
                   going_data, notgoing_data, counters_data, event_date, kicked_data
            FROM events_legacy
        """)
        cursor.execute("DROP TABLE events_legacy")

    # -3. events: add NOT NULL to chat_id - the application code always
    # provides it (the only INSERT point, always via resolve_hub_chat_id),
    # this just makes the schema enforce what the app already guarantees.
    # Any pre-existing row that somehow has a NULL chat_id is dropped
    # during the rebuild (orphaned data with no valid parent chat, not
    # usable regardless) rather than failing the whole migration - this
    # should never actually happen in practice.
    cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='events'")
    _events_row = cursor.fetchone()
    if _events_row and "chat_id TEXT," in (_events_row[0] or ""):
        cursor.execute("ALTER TABLE events RENAME TO events_old")
        cursor.execute("""
            CREATE TABLE events (
                event_id TEXT PRIMARY KEY,
                chat_id TEXT NOT NULL,
                message_id TEXT,
                name TEXT,
                going_icon TEXT,
                notgoing_icon TEXT,
                event_status INTEGER DEFAULT 0,
                going_data TEXT,
                notgoing_data TEXT,
                counters_data TEXT,
                event_date TEXT DEFAULT NULL,
                kicked_data TEXT DEFAULT '[]',
                feature_snapshot TEXT DEFAULT NULL,
                total_limit INTEGER DEFAULT NULL,
                waitlist_data TEXT DEFAULT '[]',
                waitlist_open INTEGER DEFAULT 0,
                waitlist_visibility TEXT DEFAULT 'hidden',
                notgoing_visibility TEXT DEFAULT 'visible',
                clickability TEXT DEFAULT 'on',
                created_by_user_id TEXT DEFAULT NULL
            )
        """)
        cursor.execute("PRAGMA table_info(events_old)")
        _old_event_cols = [c[1] for c in cursor.fetchall()]
        _common_cols = [c for c in _old_event_cols if c in {
            "event_id", "chat_id", "message_id", "name", "going_icon", "notgoing_icon",
            "event_status", "going_data", "notgoing_data", "counters_data", "event_date",
            "kicked_data", "feature_snapshot", "total_limit", "waitlist_data", "waitlist_open",
            "waitlist_visibility", "notgoing_visibility", "clickability", "created_by_user_id",
        }]
        _cols_sql = ", ".join(_common_cols)
        cursor.execute(f"""
            INSERT INTO events ({_cols_sql})
            SELECT {_cols_sql} FROM events_old WHERE chat_id IS NOT NULL
        """)
        cursor.execute("DROP TABLE events_old")

    # -3a. Add events.created_date/closed_date if still missing - runs
    # AFTER the chat_id NOT NULL rebuild above, so it always operates on
    # the already-modern table shape (a nullable ALTER TABLE ADD COLUMN
    # here is safe and simple, unlike that rebuild's full-table copy).
    cursor.execute("PRAGMA table_info(events)")
    events_cols_check = [col[1] for col in cursor.fetchall()]
    if "created_date" not in events_cols_check:
        cursor.execute("ALTER TABLE events ADD COLUMN created_date TEXT DEFAULT NULL")
    if "closed_date" not in events_cols_check:
        cursor.execute("ALTER TABLE events ADD COLUMN closed_date TEXT DEFAULT NULL")

    # 4. Rename legacy status value 'frozen' → 'passive'
    cursor.execute("UPDATE hub_users SET status = 'passive' WHERE status = 'frozen'")

    # 5. event_users: add first_name/last_name if missing (Variant B
    # unification - the display name now travels directly with each
    # row instead of needing a separate hub_users lookup at
    # render time, which is exactly the fragility class fixed for the
    # Not Going list earlier this session).
    cursor.execute("PRAGMA table_info(event_users)")
    event_users_cols = [col[1] for col in cursor.fetchall()]
    if "first_name" not in event_users_cols:
        cursor.execute("ALTER TABLE event_users ADD COLUMN first_name TEXT")
    if "last_name" not in event_users_cols:
        cursor.execute("ALTER TABLE event_users ADD COLUMN last_name TEXT")

    # 0a11. events.waitlist_joined - how many times someone JOINED this event's
    # waitlist. waitlist_data can't answer that: promotion deletes the entry, so a
    # closed event only keeps the people who never got in. Fed by a trigger rather
    # than by the click handlers because entries are appended in several places
    # (master and child clicks, ...) - a trigger sees them all.
    # It only counts GROWTH of the list (promotions/leaves shrink it, so they never
    # subtract); malformed JSON is ignored rather than failing the UPDATE. Needs
    # SQLite's JSON1 - without it the trigger is simply not created and the waitlist
    # keeps working exactly as before (stats then fall back to "still waiting").
    # Created last, after every events migration: an events-table rebuild drops triggers.
    cursor.execute("PRAGMA table_info(events)")
    if "waitlist_joined" not in [col[1] for col in cursor.fetchall()]:
        cursor.execute("ALTER TABLE events ADD COLUMN waitlist_joined INTEGER DEFAULT 0")
    cursor.execute("DROP TRIGGER IF EXISTS events_count_waitlist_joins")
    try:
        cursor.execute("SELECT json_array_length('[1]')")
        has_json1 = True
    except sqlite3.OperationalError:
        has_json1 = False
    if has_json1:
        cursor.execute("""
            CREATE TRIGGER events_count_waitlist_joins
            AFTER UPDATE OF waitlist_data ON events
            WHEN json_valid(NEW.waitlist_data)
             AND json_valid(COALESCE(OLD.waitlist_data, '[]'))
             AND json_array_length(NEW.waitlist_data) > json_array_length(COALESCE(OLD.waitlist_data, '[]'))
            BEGIN
                UPDATE events
                   SET waitlist_joined = COALESCE(waitlist_joined, 0)
                       + json_array_length(NEW.waitlist_data)
                       - json_array_length(COALESCE(OLD.waitlist_data, '[]'))
                 WHERE event_id = NEW.event_id;
            END
        """)

    # 0a12. left_pending - people a refresh confirmed as gone whose departure hasn't reached the
    # Google Sheet yet. /refreshusers deletes them from hub_users right away, so for someone
    # with no Users row (never synced - e.g. they joined and left between two refreshes) this is the
    # ONLY remaining evidence; if the sheet write fails it must survive until a later refresh succeeds.
    # left_at is fixed at first detection, so a retry produces identical dates (no duplicate log rows).
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS left_pending (
            chat_id    TEXT NOT NULL,
            user_id    TEXT NOT NULL,
            username   TEXT,
            first_name TEXT,
            last_name  TEXT,
            left_at    TEXT NOT NULL,
            PRIMARY KEY (chat_id, user_id)
        )
    """)

    # 0a13. bot_settings - every setting the owners switch, in ONE table (key / value), not a table per setting. A
    # hub's row in all_groups is deleted when the bot leaves the group, so settings live here and survive that.
    #   scope = a hub's chat_id (a per-group setting) or '*' (one setting for every group)
    #   key / value:  reopen = on|off (reopen.py)  ·  hideability = on|off (hideability.py)
    #                 hideability.<list> = show|hide, <list> in going, notgoing, waitlist, sharedgoing, sharednotgoing,
    #                 sharedwaitlist (how each foldable list starts; scope '*')
    # A new setting is a new key, not a new table. set_by / set_at: who changed it last, and when.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS bot_settings (
            scope  TEXT NOT NULL,
            key    TEXT NOT NULL,
            value  TEXT NOT NULL,
            set_by TEXT,
            set_at TEXT,
            PRIMARY KEY (scope, key)
        )
    """)
    # /joinform: the hub's questions, the one-time links that lead to the form, and what people answered.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS join_form_questions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            hub_chat_id TEXT NOT NULL,
            position    INTEGER NOT NULL,
            question    TEXT NOT NULL,
            choices     TEXT,           -- JSON list of the buttons, NULL = a free-text answer
            translations TEXT,          -- JSON {"uk": {"q": ..., "choices": [...]}, ...}: cached machine translations of this question
            form_id     INTEGER         -- join_forms.id: the form this question belongs to
        )
    """)
    # A hub can have several named forms ("default" is the one every hub starts with).
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS join_forms (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            hub_chat_id TEXT NOT NULL,
            name        TEXT NOT NULL,
            created_at  TEXT,
            UNIQUE (hub_chat_id, name)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS join_form_links (
            token          TEXT PRIMARY KEY,
            hub_chat_id    TEXT NOT NULL,
            target_chat_id TEXT NOT NULL,   -- where the person is invited after the form
            created_by     TEXT,
            created_at     TEXT,
            status         TEXT NOT NULL DEFAULT 'new',   -- new | filling | answered | done | revoked
            user_id        TEXT,            -- the one person this link belongs to (set by the first one who opens it)
            answered_at    TEXT,
            lang           TEXT,            -- the language the person picked (uk / en / es); NULL until they choose
            form_id        INTEGER,         -- join_forms.id: the form this link opens
            kind           TEXT NOT NULL DEFAULT 'single',   -- single (one person, then an invitation) | shared (anyone, no invitation) | session (one person's pass through a shared link)
            parent_token   TEXT,            -- for a session: the shared link it came from
            max_uses       INTEGER          -- for a shared link: how many people may pass through it (NULL = no limit)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS join_form_responses (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            token         TEXT NOT NULL,
            question_id   INTEGER NOT NULL,
            question_text TEXT NOT NULL,
            answer        TEXT NOT NULL,
            submitted_at  TEXT,
            UNIQUE (token, question_id)
        )
    """)
    # The separate tables earlier versions had (reopen_mode, hideability_mode, hideability_flags): copy what they hold
    # into bot_settings, then drop them. Harmless on a database that never had them.
    _existing = {r[0] for r in cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
    for _table, _key in (("reopen_mode", "reopen"), ("hideability_mode", "hideability")):
        if _table in _existing:
            cursor.execute(
                f"INSERT OR IGNORE INTO bot_settings (scope, key, value, set_by, set_at) "
                f"SELECT chat_id, ?, CASE WHEN active = 1 THEN 'on' ELSE 'off' END, set_by, set_at FROM {_table}", (_key,))
            cursor.execute(f"DROP TABLE {_table}")
    if "hideability_flags" in _existing:
        cursor.execute(
            "INSERT OR IGNORE INTO bot_settings (scope, key, value, set_by, set_at) "
            "SELECT '*', 'hideability.' || list_key, mode, set_by, set_at FROM hideability_flags")
        cursor.execute("DROP TABLE hideability_flags")

    # 0a14. actions_outbox - Actions-tab rows waiting to be written to the Google Sheet (see actions_log.py): a click only
    # queues its row here and a background task writes the rows of a burst in one go. A row is deleted once the sheet has it.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS actions_outbox (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            hub_chat_id TEXT NOT NULL,
            row_json    TEXT NOT NULL,
            attempts    INTEGER NOT NULL DEFAULT 0,
            created_at  TEXT,
            last_error  TEXT
        )
    """)

    # 0a17. The join form became multilingual: a question keeps cached translations, a link remembers the person's language.
    for table, column in (("join_form_questions", "translations"), ("join_form_links", "lang")):
        existing = [r[1] for r in cursor.execute(f"PRAGMA table_info({table})").fetchall()]
        if existing and column not in existing:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")

    # 0a18. actions_outbox remembers why its last try failed.
    existing = [r[1] for r in cursor.execute("PRAGMA table_info(actions_outbox)").fetchall()]
    if existing and "last_error" not in existing:
        cursor.execute("ALTER TABLE actions_outbox ADD COLUMN last_error TEXT")

    # 0a19. Several forms per hub, and two kinds of link. Columns first, then every existing question and link is attached
    # to the hub's "default" form (its language, kept in bot_settings under joinform.lang, stays where it is).
    for table, column, ddl in (
            ("join_form_questions", "form_id", "INTEGER"),
            ("join_form_links", "form_id", "INTEGER"),
            ("join_form_links", "kind", "TEXT NOT NULL DEFAULT 'single'"),
            ("join_form_links", "parent_token", "TEXT"),
            ("join_form_links", "max_uses", "INTEGER")):
        existing = [r[1] for r in cursor.execute(f"PRAGMA table_info({table})").fetchall()]
        if existing and column not in existing:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    for table in ("join_form_questions", "join_form_links"):
        hubs = [r[0] for r in cursor.execute(f"SELECT DISTINCT hub_chat_id FROM {table} WHERE form_id IS NULL").fetchall()]
        for hub in hubs:
            cursor.execute("INSERT OR IGNORE INTO join_forms (hub_chat_id, name, created_at) VALUES (?, 'default', ?)", (hub, _now()))
            form_id = cursor.execute("SELECT id FROM join_forms WHERE hub_chat_id = ? AND name = 'default'", (hub,)).fetchone()[0]
            cursor.execute(f"UPDATE {table} SET form_id = ? WHERE hub_chat_id = ? AND form_id IS NULL", (form_id, hub))

    # 0a15. bot_lock (a table of one row) became the global setting `bot.locked` in bot_settings.
    cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'bot_lock'")
    if cursor.fetchone():
        row = cursor.execute("SELECT locked FROM bot_lock WHERE id = 1").fetchone()
        if row and row[0]:
            cursor.execute(
                "INSERT OR IGNORE INTO bot_settings (scope, key, value, set_by, set_at) VALUES (?, ?, '1', NULL, ?)",
                (GLOBAL_SCOPE, LOCK_KEY, _now()))
        cursor.execute("DROP TABLE bot_lock")

    # 0a16. events lost its four JSON roster columns (going_data, notgoing_data, counters_data, kicked_data): since the
    # unified event_users model every roster lives in event_users, and new events only ever stored empty placeholders there.
    # An event that was never touched since then may still hold its people ONLY in those columns - move them first (the same
    # step a click used to do), then drop the columns. On an SQLite too old for DROP COLUMN (< 3.35) they are just left unused.
    cursor.execute("PRAGMA table_info(events)")
    legacy_cols = [c[1] for c in cursor.fetchall() if c[1] in ("going_data", "notgoing_data", "counters_data", "kicked_data")]
    if legacy_cols:
        def _json(raw, empty):
            try:
                value = json.loads(raw) if raw else empty
            except (TypeError, ValueError):
                return empty
            return value if isinstance(value, type(empty)) else empty

        wanted = ["event_id", "chat_id"] + legacy_cols
        for row in cursor.execute(f"SELECT {', '.join(wanted)} FROM events").fetchall():
            data = dict(zip(wanted, row))
            migrate_event_to_event_users(
                cursor, data["event_id"], data["chat_id"],
                _json(data.get("going_data"), []), _json(data.get("notgoing_data"), []),
                _json(data.get("counters_data"), {}), _json(data.get("kicked_data"), []))
        for col in legacy_cols:
            try:
                cursor.execute(f"ALTER TABLE events DROP COLUMN {col}")
            except sqlite3.OperationalError:
                break


def _create_indexes(cursor):
    # Indexes for the lookups that are not served by a primary key (CREATE IF NOT EXISTS: safe on an existing database).
    for name, table, columns in (
        ("idx_events_chat",          "events",              "chat_id, event_status"),
        ("idx_event_shares_chat",    "event_shares",        "chat_id"),
        ("idx_join_questions_hub",   "join_form_questions", "hub_chat_id, position"),
        ("idx_join_links_user",      "join_form_links",     "user_id, status"),
        ("idx_join_links_hub",       "join_form_links",     "hub_chat_id"),
    ):
        cursor.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({columns})")
