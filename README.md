# Telegram Event Bot

A Telegram bot that manages RSVP-style events inside groups: create an
event with a Going/Not Going keyboard, track who's coming, share it to
other groups/channels, and export attendance to Google Sheets. Includes a
FREE/PRO subscription model with a per-feature tier and usage-limit system
that an owner can adjust live via `/updatefeature`, without a
redeploy.

Run `/help` inside the bot for the full command reference - this README
covers setup and architecture, not day-to-day usage.

## Project layout (4.14)

| File | What is in it |
|---|---|
| `main.py` | wiring: every handler, startup, the daily housekeeping task |
| `handlers.py` | `/newevent`, `/editevent`, `/deleteevent`, `/notify`, `/shareevent`, `/waitlist`, the text router |
| `users.py` | `/adduser`, `/updateuser`, `/listusers`, `/refreshusers` (`-all`) |
| `stats.py` | `/stats` and its Users / Distribution screens, the owner report |
| `owner.py` | owner commands: `/setsub`, `/updatefeature`, `/showtable`, `/lockbot`, `/version`, `/allgroups`, `/allchannels` |
| `subscription.py` | tier checks (`is_premium`, `has_feature`, `require_feature`), `/setsheet`, `/plan` |
| `aliases.py`, `monitors.py` | `/alias`, `/monitor` |
| `db.py` / `db_schema.py` | queries and helpers / CREATE TABLEs, seed rows, migrations, indexes |
| `event_engine.py`, `keyboard.py` | the event buttons and the posts |
| `help_system.py`, `help_details.py` | `/help` and `/help <command>` |
| `tests/` | `test_handlers_*.py` by topic, helpers in `tests/handler_helpers.py` |

## Stack

- Python 3.9+, [python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot) 20.3
- SQLite (local file, `database.db`) - all bot state
- Google Sheets via `gspread_asyncio` - optional, per-hub export (PRO) and a
  control sheet (owner-only, always on)
- Docker Compose for deployment

## Running it

```bash
cp .env.example .env   # fill in BOT_TOKEN, GOOGLE_CREDENTIALS_JSON, OWNER_USER_IDS, CONTROL_SHEET_ID (optional: RICH_DEBUG=1 logs the HTML of /hideability posts)
docker compose up -d --build
docker compose logs bot | grep "Bot v"
```

**Persisting the database across rebuilds** - `docker-compose.yml` must
mount the DB file outside the container, or every rebuild starts fresh:

```yaml
services:
  bot:
    volumes:
      - ./database.db:/app/database.db
```

See `tests/README.md` for running the test suite.

## Database and Google Sheets schema

SQLite tables and Google Sheets tabs shown together, grouped into three
non-overlapping zones, with relationship lines showing *which DB table's
data ends up in which Sheet tab*. Every table/tab shows its full column
list; bold fields are primary/unique keys. Table positions within each
zone are chosen to minimize crossing lines.

![Database and Google Sheets schema](docs/db_sheets_schema.svg)

> **Notes on non-obvious schema decisions** (`db.py`'s own `init_db()`
> is the definitive, always-current source of truth for exact column
> lists; the diagram above is now regenerated to match):
> - `events.waitlist_joined` counts how many times someone joined an event's
>   waitlist. `waitlist_data` can't answer that - promotion deletes the entry, so a
>   closed event only keeps the people who never got in. A trigger
>   (`events_count_waitlist_joins`, created in `init_db`) adds the growth of
>   `waitlist_data` to it, because entries are appended in several places; it is
>   skipped on a SQLite build without JSON1 (the waitlist itself is unaffected).
> - `hub_chats` is the one table of a hub's other chats: its aliases (`/alias add`), the monitored ones (`/monitor add`, `is_monitored`) and the chats an event is shared to; `owner_chat_id` is the hub it belongs to.
> - `left_pending` holds people a refresh confirmed as gone whose departure hasn't reached the Google
>   Sheet yet. `/refreshusers` deletes them from `hub_users` immediately, so for someone with no
>   `Users` row it is the only evidence left. Entries are dropped once the sheet has them; the stored
>   time is the first detection, so a retry writes identical dates (no duplicate log rows).
> - `actions_outbox` holds the `Actions`-tab rows waiting to be written to the Google Sheet (`actions_log.py`): a click queues its row here and a background task appends the rows of a burst in one go, then deletes them. A failed write is retried; a restart picks up what was waiting.
> - `join_forms`, `join_form_questions`, `join_form_links` and `join_form_responses` belong to the join form (a hub can have several named forms: `join_forms`, `form_id` on questions and links; a link is `kind` single = one person + an invitation, shared = anyone, no invitation, session = one person's pass through a shared link, `parent_token`, `max_uses`) (`joinform.py`, PRO feature `join_form`): the hub's questions (up to 4, free text or buttons; `translations` caches their machine translations into the other two languages as JSON), the one-time links to the form (`status` new -> filling -> answered -> done, `user_id` = the one person the link belongs to, `lang` = the language the person picked: uk / en / es) and one row per answer - always in the question's SOURCE language. With a bound sheet the answers also go to a `JoinForm` tab (columns = the question texts).
> - `bot_settings` holds every setting the owners switch, in ONE table (`scope`, `key`, `value`, who and when) - a new
>   setting is a new key, not a new table. `scope` is a hub's chat id, or `*` for a setting that is the same for every
>   group. It is separate from `all_groups` because a hub's row there is deleted when the bot leaves the group, and the
>   settings must outlive that. Keys: `reopen` (`on`/`off`: the owner-controlled 🔓 Reopen button), `hideability`
>   (`on`/`off`: whether `/hideability` has made the lists of the hub's event posts collapsible - the folding itself
>   lives on each viewer's screen, nothing about it is stored) and `joinform.lang` (`uk`/`en`/`es`: the language the hub's join form is written in) and `gemini.model` (scope `*`: the Gemini model that translates the join form, changed with `/geminimodel`; `set_by`/`set_at` say who and when; until it is set the built-in default is used) and `hideability.<list>` (`show`/`hide`, scope `*`: how
>   each of the six foldable lists STARTS - `going`, `notgoing`, `waitlist`, `sharedgoing`, `sharednotgoing`,
>   `sharedwaitlist`; set with `/hideability -g show` etc.; a list without a row has the built-in default, Going shown
>   and everything else hidden). Databases from before it had the tables `reopen_mode`, `hideability_mode` and
>   `hideability_flags`: at start-up their rows are copied here and the tables dropped.
> - `events.waitlist_open` (the old boolean open/closed flag) has been
>   physically dropped - superseded by `waitlist_visibility`
>   (visible/hidden/onlycount), which no code path had read `waitlist_open`
>   through for a long time. The migration backfills `waitlist_visibility`
>   from the old boolean for any pre-existing row (`1` → `visible`, `0` →
>   `hidden`) before dropping the column, so no existing event's setting
>   is lost.
> - `hub_users`' primary key is now `(chat_id, user_id)`, not
>   `(chat_id, username)` - a Telegram `@username` isn't a permanent
>   identity (it can change, and a since-abandoned one can be reused by
>   a completely different person), which caused a real incident where
>   a still-present admin was incorrectly removed by `/refreshusers`.
>   `user_id` is `NOT NULL` and must be numeric (both enforced by
>   `track_user()` and by the migration that re-keys an older table).
> - `events` gained two new columns: `created_date` and `closed_date`
>   (both `TEXT`, `now2ddmmyy()`-formatted). Previously these values
>   were only ever written to the bound Google Sheet, never persisted
>   in the DB itself. Set once at `/newevent` (`created_date`) and once
>   at Save&Close/Cancel/Directclose (`closed_date`, via
>   `COALESCE(?, closed_date)` so unrelated actions like a kick or a
>   guest-count edit never clear an already-set value). The Sheets
>   Events tab export reuses these exact persisted values rather than
>   computing a fresh timestamp at write time. `created_date` is also
>   how `/stats [period]` filters events into a time window (parsed in
>   Python, since `now2ddmmyy()`'s `DD.MM.YYYY` format doesn't sort
>   correctly as a raw SQL string comparison) - an event with no
>   `created_date` at all is excluded from any specific period but
>   still counted under "all time". Events closed before this
>   change has NULL `created_date`/`closed_date` in the DB (the same
>   values still sit in the Sheet; the one-time script that copied them back was removed once it had been run).
> - The `/lockbot` global emergency switch lives in `bot_settings` as the key `bot.locked`
>   (`1`/`0`); the old single-row `bot_lock` table was folded into it and is dropped at startup (see
>   [Global lock](#global-lock-and-command-destination-classification) below).
> - `events` no longer has the four legacy roster JSON columns (`going_data`, `notgoing_data`,
>   `counters_data`, `kicked_data`): everybody, the hub's own participants included, lives in `event_users`.
>   An older database is migrated at startup - each event's JSON roster is moved into `event_users`, then the
>   columns are dropped.
> - `all_groups`/`all_channels` gained a `role` column - the bot's OWN
>   status in that chat (`MEMBER`/`ADMIN`), tracked live via
>   `on_my_chat_member_update`'s `member ↔ administrator` transition
>   (previously silently ignored - the bot's own promotion/demotion
>   without leaving a chat was never recorded). Powers `/stats -o`'s
>   admin-rights counts and is now exported as both `GROUPS`' and
>   `CHANNELS`' `ROLE` column on the Control Sheet (initially only
>   `CHANNELS` got it - a real gap, fixed). Chats added (or already
>   admin-status) before this feature existed, whose role hasn't
>   changed SINCE deploying it, still have the column's default until a
>   resync - `scripts/sync_bot_roles.py` queries Telegram's live
>   `getChatMember` for every ALREADY-registered chat and backfills the
>   real current role; safe to run repeatedly. **Platform limitation,
>   not fixable in code:** Telegram's Bot API has no "list every chat
>   I'm in" method at all - a chat the bot was added to before
>   `on_my_chat_member_update` ever ran (i.e. before this whole
>   presence-tracking feature existed in any form) has literally no row
>   in `all_groups`/`all_channels` at all, and the sync script can't
>   discover it either, since it only iterates chat_ids ALREADY in
>   those tables. The only fix is removing and re-adding the bot to
>   that specific chat, which triggers a fresh `my_chat_member` event.
> - If Google Sheets writes were broken for a period (bad/expired
>   credentials, etc.), any event created/closed/cancelled during that
>   window exists in the DB but is missing from Sheets entirely -
>   `scripts/sync_events_to_sheets.py` finds every DB event (created
>   within the last `--days`, default 21) absent from a hub's own
>   Events tab and backfills it, plus EventUsers for closed events and
>   an APPROXIMATE Actions reconstruction (one row per person's final
>   going/notgoing/kicked status, not their real per-click history,
>   which the DB never stored in the first place - only added when
>   that event has zero genuine Actions rows already). Only ever adds
>   missing rows, never edits an existing one, safe to run repeatedly.
> - `scripts/audit_event_users.py` is the READ-ONLY counterpart: for every hub with a
>   Sheet it checks that the event's roster in `event_users` matches the `EventUsers`
>   tab (missing / extra / doubled ids, rows left over for an event that is open
>   again) and the `Events` tab (status, AMOUNT), and lists people typed in by
>   name whose real Telegram id is stored nowhere. With `--telegram --to <chat id>` it
>   also reads each closed event's post back by forwarding it (the Bot API has no way
>   to read an old message) - which can only confirm that a post is up to date with
>   the DB, since the post is rendered from it, and which shows ids only for
>   clickable names. Exit code 1 when it finds a problem. Never writes anything.
> - `scripts/repair_event_users.py` fixes what the audit finds, taking the database as
>   the truth (the posts are rendered from it): it replaces an event's `EventUsers`
>   rows with its real roster, corrects or adds the `Events` row and removes the rows
>   of an event that is not closed. A dry run unless `--apply` is given; with
>   `--resolve-ids` it also gives people typed in by name their real Telegram id once
>   the bot has seen them. It audits again afterwards and says what is left.
> - `scripts/fix_eventusers_ids.py` makes sure the `EventUsers` tab holds real numeric
>   user ids: where a row has a username (someone typed in with Add Extra Member before
>   the bot had seen them) it looks the name up - case-insensitively, also among earlier
>   usernames - in the hub's `Users` tab and the tracked users of the hub's chats, and
>   writes the id into the tab AND into `event_users` (the tab is written from it). Names
>   nobody is known by, names that fit several ids and people already listed with their
>   id are left alone and listed. A dry run unless `--apply`; never guesses.
> - `scripts/check_events_amount.py` checks the last column of the `Events` tab (the
>   headcount written at Save & Close or at Cancel: going people plus every guest, from every chat;
>   0 for an open event) against `event_users`, shows both numbers and how
>   the database one is made up, and with `--apply` corrects only the wrong cells.

- **Gray** = SQLite table (single database, source of truth)
- **Blue** = Control Sheet - **one** spreadsheet, shared across the whole bot
- **Green** = Per-hub Sheet - **one separate spreadsheet per hub**, bound via `/setsheet` (shown as a stacked block to indicate multiple instances)

Key relationships:
- `all_groups.sheet_id` is the only link from a hub to its bound Google
  Sheet - `get_sheet_for_chat(chat_id)` is a direct `all_groups` lookup
  (PRO + active subscription + a sheet_id set, otherwise `None`). It's
  always called with the **hub's** chat_id, never a child chat's - every
  event's `events.chat_id` is always the hub it was created in, so
  callers never need to resolve a child chat up to its owner.
- `events.chat_id` is always the **hub** (main group) the event was
  created in; `event_shares` links that same `event_id` to every child
  chat it was shared to.
- `all_features` is read live on every gated action (`has_feature()`,
  `get_feature_limit_for_chat()`) - there's no cache, so
  `/updatefeature` takes effect immediately. `limit_count` is a single
  value that only ever caps usage while a chat's tier is exactly AT the
  feature's `min_tier` - any tier above is unlimited by construction,
  so there's no way to misconfigure a higher tier as more restricted
  than a lower one.
- `command_log` (every command run, incl. DMs) is DB-only - it has no
  Sheets counterpart, so it's omitted from the diagram above.
  `all_chats_bot_log` (add/remove history) IS mirrored to the Control
  Sheet's `chats_log` tab - see the column reference below.

**Full column reference:**

**Control Sheet** (`CONTROL_SHEET_ID` in `.env`, one per bot deployment,
owner-only, always kept in sync regardless of tier):

| Tab | Columns | Written by |
|---|---|---|
| `GROUPS` | CHAT_ID, CHAT_NAME, TYPE, SHEET_ID, SHEET_NAME, SUBS_DATE_START, SUBS_DATE_END, VISIBILITY, DATE_BOT_ADD, ROLE | mirrors `all_groups`, on every `/setsub` |
| `CHANNELS` | CHAT_ID, CHAT_NAME, VISIBILITY, DATE_BOT_ADD, ROLE | mirrors `all_channels` |
| `BOTCONFIG` | FEATURE_KEY, FEATURE, FREE, PRO, OWNER, DESCRIPTION | mirrors `all_features`, on every `/updatefeature` |
| `chats_log` | CHAT_ID, DATE_BOT_ADD, DATE_BOT_REMOVE | mirrors `all_chats_bot_log` - the historical add/remove trail, pushed immediately whenever the bot is removed from a group/channel |

**Per-hub Sheet** (bound via `/setsheet`, PRO-only - a FREE hub writes
nothing to Sheets at all):

| Tab | Columns | Written by |
|---|---|---|
| `Users` | USER_ID, FIRST_NAME, LAST_NAME, USER_NAME, CHAT_ID, STATUS, DATE_start, DATE_end, ARCHIVED_USER_NAME, ARCHIVED_FULL_NAME | `/refreshusers`, `/refreshusers -all` - one row per (user, chat); STATUS flips MEMBER/LEFT rather than deleting rows; an earlier @username goes to ARCHIVED_USER_NAME (comma-separated), an earlier "First Last" to ARCHIVED_FULL_NAME (column J, " \| "-separated, newest 20; the header is added automatically if J is free) |
| `Events` | EVENT_ID, EVENT_NAME, CREATED_DATE, CREATED_BY, EVENT_DATE, CLOSED_AT, STATUS, AMOUNT (some templates call it GOING_COUNT - the bot and the scripts go by column position) | row appended on `/newevent`, columns F:H updated on Save & Close - CREATED_DATE/CLOSED_AT reuse `events.created_date`/`closed_date` (real DB columns, see the schema note above), not a timestamp computed fresh at Sheets-write time |
| `Actions` | EVENT_ID, ACTION, USER_NAME, USER_ID, DATE, CHAT_ID | every button click (going/notgoing/kick/save/...) - CHAT_ID is which chat the click happened in (the hub or a specific child chat). A click only queues its row (SQLite `actions_outbox`); a background task writes the rows to the sheet a few seconds later, in one append, so the click itself never waits for Google |
| `EventUsers` | EVENT_ID, USER_ID | final attendee list, written once at Save & Close (main chat + every child chat combined) |
| `UserPresenceLog` | USER_ID, CHAT_ID, DATE_start, DATE_end | one row per ended stay, written BEFORE the person is flipped to LEFT, into the hub's sheet (monitored chats included); stays missing from it are backfilled on the next refresh |

## How the DB and Sheets interact

SQLite is the source of truth and the only thing the bot ever *reads* back
- Sheets is a write-mostly export layer, never read to make a decision:

1. Every command works even with `GOOGLE_CREDENTIALS_JSON` unset or Sheets
   unreachable. `get_sheet_for_chat()` is a pure DB lookup (no network
   call) returning `None` for FREE tier or no sheet bound; separately,
   each `sync_*` function wraps its own `open_spreadsheet()`/API calls in
   a try/except that logs and returns on failure instead of raising -
   either way, a Sheets problem never blocks the user-facing action.
2. `all_groups`/`all_channels`/`all_features` are pushed to the Control
   Sheet *after* every write to those tables (`_push_control_sheet_*`),
   not read back from it - the Control Sheet is a live mirror for the
   owner to view, never a config source.
3. Per-hub tabs only ever get appended/updated in response to a specific
   SQLite-driven action (a button click, `/refreshusers`, Save & Close) -
   nothing about how the bot behaves is ever decided by what's currently
   in the Sheet.

## Global lock and command destination classification

`/lockbot on` (owner-only) is a switch (`bot_settings` key `bot.locked`) checked
by a dedicated handler (`main.py`'s `lock_gate`) registered *before every
other handler in the application* - when active, every command and button
click from anyone outside `OWNER_USER_IDS` is stopped immediately, with one
deliberate exception: Going/Not Going/ADD/Drop/ALL clicks on an
already-posted event still work for everyone, so a lockdown doesn't strand
people mid-RSVP on an event an owner already put up. Every other action
(admin verification buttons, Add Extra Member, all commands) is blocked.

Separately, every command falls into one of three categories describing
*where its result lands* relative to *where it was typed* (a group directly,
or a DM with the bot) - tracked explicitly in `utils.COMMAND_DESTINATION_TYPE`
and enforced for the DM-only category via `utils.require_dm_only()`:
1. **Dual-callable, result follows the caller** (the default - most commands).
2. **Dual-callable, but the result always lands in the group** (`/newevent`,
   `/editevent`, `/deleteevent`, `/shareevent`, `/notify`) - e.g. `/notify`'s ping always
   goes to the group via `send_message`, since pinging people from inside a
   DM wouldn't reach them where they need to respond.
3. **DM only** (`/switchgroup`, `/start`, and every owner-only command) -
   calling one of these from a group gets an explicit rejection, not silence.

## Command reference notes (4.14)

- `/alias add|remove|list` (was `/setalias`, `/removealias`, `/listaliases`) and `/monitor add|remove|list` (was `/addmonitor`, `/removemonitor`, `/listmonitors`).
- `/plan` (was `/status`). `/allgroups` and `/allchannels` stay separate commands.
- `/events [open]`, `/forgetuser <user id>`, `/settings` (owner, DM), `/joinform answers [n]` and `/help <command>` are new.
- `command_log` keeps 90 days (`COMMAND_LOG_RETENTION_DAYS`, pruned daily); `actions_outbox.last_error` says why a Sheets write failed.

## Schema changes in 4.15

- `main_group_users` is now `hub_users` and `sub_chats` is now `hub_chats` (a chat linked to a hub: an alias and/or a monitored flag). An existing database is renamed in place on the first start (rows, keys and indexes are kept; `init_db` is safe to run again).
- `PRAGMA user_version` is set (`db.SCHEMA_VERSION`, 2 from this release) so the file says which generation it is.
- Not changed on purpose: the waitlist still lives in `events.waitlist_data`, `all_groups` / `all_channels` are still two tables, and there are no foreign keys yet.
