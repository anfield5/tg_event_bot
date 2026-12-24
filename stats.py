"""
/stats: the per-group report (events, attendance, unique people, comparison with the previous period), the Users and
Distribution screens, and the owner's bot-wide report (/stats -o). Moved out of handlers.py in 4.14.
"""
import json
import re
from collections import Counter
from datetime import datetime, timedelta

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

from config import ICON_STATS, ICON_WARNING, OWNER_USER_IDS
from utils import escape_markdown, is_real_admin, require_owner, _str_or_none
from utils import parse_stored_date as _parse_stat_date
from db import get_connection
from event_engine import _mention_link
from hub_resolver import resolve_hub_chat_id, register_hub_command
from subscription import require_premium


# Variant 4 (text argument, as requested): "<number><unit>" - d(ays)
# 1-99999, w(eeks) 1-9999, m(onths) 1-999, y(ears) 1-99 - or "all" for
# no filter. The 3 keyboard buttons below use "all"/"1y"/"6m", which
# this same format already covers natively (1 year, 6 months), so one
# parser/validator serves both the text argument and the buttons.
STATS_PERIOD_RANGES = {
    "d": (1, 99999),
    "w": (1, 9999),
    "m": (1, 999),
    "y": (1, 99),
}
STATS_UNIT_NAMES = {"d": "day", "w": "week", "m": "month", "y": "year"}


def _parse_stats_period(text: str):
    """
    Returns (period_key, error_message) - period_key is "all" or a
    normalized "<number><unit>" string on success (error_message is
    None); on failure period_key is None and error_message explains
    why, ready to send straight to the user.
    """
    if not text:
        return "all", None
    text = text.strip().lower()
    if text == "all":
        return "all", None

    m = re.fullmatch(r"(\d+)([dwmy])", text)
    if not m:
        return None, (
            f"{ICON_WARNING} Invalid period `{escape_markdown(text)}`\\. "
            f"Use a number \\+ `d`/`w`/`m`/`y` \\(e\\.g\\. `30d`, `4w`, `6m`, `2y`\\), or `all`\\."
        )

    amount, unit = int(m.group(1)), m.group(2)
    low, high = STATS_PERIOD_RANGES[unit]
    if not (low <= amount <= high):
        return None, (
            f"{ICON_WARNING} `{amount}{unit}` is out of range\\. "
            f"Valid `{unit}` range is {low}\\-{high}\\."
        )
    return f"{amount}{unit}", None


def _stats_period_label(period: str) -> str:
    if period == "all":
        return "All Time"
    amount, unit = int(period[:-1]), period[-1]
    name = STATS_UNIT_NAMES[unit]
    if amount == 1:
        return f"Last {name.capitalize()}"
    return f"Last {amount} {name}s"


def _stats_period_cutoff(period: str):
    if period == "all":
        return None
    amount, unit = int(period[:-1]), period[-1]
    if unit == "d":
        return datetime.now() - timedelta(days=amount)
    if unit == "w":
        return datetime.now() - timedelta(weeks=amount)
    if unit == "m":
        # Simple, dependency-free approximation (30 days/month) -
        # exact calendar-month arithmetic isn't worth the complexity
        # for a usage-stats cutoff.
        return datetime.now() - timedelta(days=amount * 30)
    if unit == "y":
        return datetime.now() - timedelta(days=amount * 365)


def _previous_period_window(period: str):
    """(start, end) of the period right before this one (same length), or None for "all"."""
    cutoff = _stats_period_cutoff(period)
    if cutoff is None:
        return None
    return cutoff - (datetime.now() - cutoff), cutoff


def _closed_event_ids_for_period(chat_id: str, period: str, window=None):
    """
    Shared by _compute_stats and _compute_top_users. Returns
    (events_amount, closed_event_ids) for this hub within the given
    period - see _compute_stats' own docstring for the exact
    created_date filtering rules (Python-side parsing, events with no
    created_date excluded from any specific period but included in
    "all").
    """
    cutoff = _stats_period_cutoff(period)

    def _within_period(created_date_raw):
        if window is not None:                                    # an explicit [start, end) range, e.g. the previous period
            try:
                return window[0] <= datetime.strptime(created_date_raw, "%d.%m.%Y %H:%M:%S.%f") < window[1]
            except (TypeError, ValueError):
                return False
        return _created_within_period(created_date_raw, cutoff)

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT event_id, event_status, created_date FROM events WHERE chat_id = ?", (chat_id,))
        all_rows = [r for r in cursor.fetchall() if _within_period(r[2])]

    events_amount = len(all_rows)
    closed_event_ids = [r[0] for r in all_rows if r[1] == 2]
    return events_amount, closed_event_ids


def _created_within_period(created_date_raw, cutoff) -> bool:
    """
    The single definition of "this event belongs to the period" (see
    _compute_stats' docstring): strict-parse events.created_date; an event with
    no/unreadable created_date is excluded from any specific period but
    included in "all" (cutoff is None).
    """
    if cutoff is None:
        return True
    if not created_date_raw:
        return False
    try:
        return datetime.strptime(created_date_raw, "%d.%m.%Y %H:%M:%S.%f") >= cutoff
    except ValueError:
        return False


def _fmt_stat_number(x) -> str:
    """19.0 -> '19', 19.4 -> '19.4'."""
    if isinstance(x, float):
        return f"{x:.1f}".rstrip("0").rstrip(".")
    return str(x)


def _event_attendance(cursor, event_ids) -> dict:
    """
    {event_id: (going, guests, notgoing)}. Same counting rules as _compute_stats:
    one unified event_users query per event; an event without event_users rows counts as zeros.
    """
    result = {}
    for event_id in event_ids:
        cursor.execute("SELECT status, guests FROM event_users WHERE event_id = ?", (event_id,))
        rows = cursor.fetchall()
        if rows:
            going = sum(1 for status, _g in rows if status == "going")
            guests = sum((g or 0) for _s, g in rows)
            notgoing = sum(1 for status, _g in rows if status == "notgoing")
        else:
            going = guests = notgoing = 0
        result[event_id] = (going, guests, notgoing)
    return result


def _compute_event_breakdown(chat_id: str, period: str = "all") -> dict:
    """
    Everything /stats shows beyond created/closed/headcount: how events ended
    (closed / cancelled / still open), the guest share of attendance, "not going"
    clicks, and - for closed events that had a -limit - how full they got and how
    the waitlist behaved. Uses the same period rule as the rest of /stats.

    "Hit the limit" = final headcount reached the limit, OR anyone ever joined the
    waitlist (a waitlist only exists while an event is full). "Joined" is the
    larger of the join counter (events.waitlist_joined, counted since it was
    introduced) and the people still waiting at close, so an older event can never
    show fewer joiners than it demonstrably had.
    """
    cutoff = _stats_period_cutoff(period)
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT event_id, event_status, created_date, total_limit, waitlist_data, waitlist_joined "
            "FROM events WHERE chat_id = ?", (chat_id,),
        )
        rows = [r for r in cursor.fetchall() if _created_within_period(r[2], cutoff)]
        closed = [r for r in rows if r[1] == 2]
        attendance = _event_attendance(cursor, [r[0] for r in closed])

    created = len(rows)
    going_total = sum(g for g, _x, _n in attendance.values())
    guests_total = sum(x for _g, x, _n in attendance.values())
    headcount = going_total + guests_total

    limited = None
    fills, headcounts, limits, hit, joined, waiting = [], [], [], 0, 0, 0
    for event_id, _status, _created, limit, waitlist_raw, joined_raw in closed:
        if not limit or limit <= 0:
            continue
        going, guests, _n = attendance[event_id]
        event_headcount = going + guests
        try:
            still_waiting = len(json.loads(waitlist_raw or "[]"))
        except ValueError:
            still_waiting = 0
        event_joined = max(joined_raw or 0, still_waiting)
        fills.append(min(100.0, event_headcount * 100.0 / limit))
        headcounts.append(event_headcount)
        limits.append(limit)
        if event_headcount >= limit or event_joined > 0:
            hit += 1
        joined += event_joined
        waiting += still_waiting
    if limits:
        n = len(limits)
        limited = {
            "events": n,
            "avg_fill_pct": int(round(sum(fills) / n)),
            "avg_headcount": round(sum(headcounts) / n, 1),
            "avg_limit": round(sum(limits) / n, 1),
            "hit_limit": hit,
            "waitlist_joined": joined,
            "waitlist_waiting": waiting,
        }

    return {
        "created": created,
        "closed": len(closed),
        "cancelled": sum(1 for r in rows if r[1] == -1),
        "open": sum(1 for r in rows if r[1] in (0, 1)),
        "completed_pct": int(round(len(closed) * 100.0 / created)) if created else None,
        "headcount": headcount,
        "guests": guests_total,
        "guests_pct": int(round(guests_total * 100.0 / headcount)) if headcount else None,
        "notgoing": sum(nn for _g, _x, nn in attendance.values()),
        "limited": limited,
    }


def _owner_subscription_stats(groups, now) -> dict:
    """PRO bookkeeping for /stats -o. PRO = ACTIVE (see _compute_owner_stats' docstring)."""
    d30 = now - timedelta(days=30)
    active_pro = set()
    expiring7 = expiring30 = expired30 = 0
    for chat_id, _name, gtype, end_raw, _added, _role in groups:
        if gtype != "PRO":
            continue
        end = _parse_stat_date(end_raw)
        if end is None:
            continue
        if end > now:
            active_pro.add(chat_id)
            if end <= now + timedelta(days=7):
                expiring7 += 1
            if end <= now + timedelta(days=30):
                expiring30 += 1
        elif end >= d30:
            expired30 += 1
    return {"active_pro": active_pro, "expiring7": expiring7, "expiring30": expiring30, "expired30": expired30}


def _owner_growth_stats(groups, channels, log_rows, now) -> dict:
    """Chats the bot was added to / removed from in the last 7 and 30 days."""
    d7, d30 = now - timedelta(days=7), now - timedelta(days=30)
    adds = [_parse_stat_date(g[4]) for g in groups]
    adds += [_parse_stat_date(c[0]) for c in channels]
    adds += [_parse_stat_date(row[0]) for row in log_rows]
    removes = [_parse_stat_date(row[1]) for row in log_rows]

    def _since(dates, since):
        return sum(1 for d in dates if d is not None and d >= since)

    return {"added7": _since(adds, d7), "added30": _since(adds, d30),
            "removed7": _since(removes, d7), "removed30": _since(removes, d30)}


def _owner_activity_stats(groups, active_pro, command_rows, events, attendance, now) -> dict:
    """Active/dormant groups, event totals, people served, top commands and top groups."""
    d7, d30 = now - timedelta(days=7), now - timedelta(days=30)
    group_ids = {g[0] for g in groups}
    names = {g[0]: (g[1] or g[0]) for g in groups}
    commands = [(chat_id, cmd, _parse_stat_date(ts)) for chat_id, cmd, ts in command_rows]
    evs = [(eid, chat_id, status, _parse_stat_date(created), _parse_stat_date(closed))
           for eid, chat_id, status, created, closed in events]

    def _active_groups(since):
        ids = {c for c, _cmd, d in commands if d is not None and d >= since and c in group_ids}
        for _eid, chat_id, _st, created, closed in evs:
            if chat_id in group_ids and any(d is not None and d >= since for d in (created, closed)):
                ids.add(chat_id)
        return ids

    active7, active30 = _active_groups(d7), _active_groups(d30)
    recent = [e for e in evs if e[3] is not None and e[3] >= d30]

    def _served(event_list):
        return sum(attendance[e[0]][0] + attendance[e[0]][1] for e in event_list if e[2] == 2)

    cmd_counts = Counter(cmd for _c, cmd, d in commands if d is not None and d >= d30)
    group_cmds = Counter(c for c, _cmd, d in commands if d is not None and d >= d30 and c in group_ids)
    group_events = Counter(e[1] for e in recent if e[1] in group_ids)
    ranked = sorted(group_ids, key=lambda c: (-(group_cmds[c] + group_events[c]), names[c]))
    top_groups = [
        (names[c], group_cmds[c], group_events[c], "PRO" if c in active_pro else "FREE")
        for c in ranked if group_cmds[c] + group_events[c] > 0
    ][:5]
    return {
        "active7": len(active7), "active30": len(active30), "dormant": len(groups) - len(active30),
        "events_created": len(evs), "events_closed": sum(1 for e in evs if e[2] == 2),
        "events_created30": len(recent), "events_closed30": sum(1 for e in recent if e[2] == 2),
        "served": _served(evs), "served30": _served(recent),
        "top_commands": cmd_counts.most_common(5),
        "top_groups": top_groups,
    }


def _compute_owner_stats(now=None) -> dict:
    """
    The bot-wide numbers behind /stats -o. `now` is injectable for tests.
    - "PRO" means an ACTIVE subscription, exactly like is_premium(): type='PRO' with a
      subs_date_end in the future. Nothing rewrites `type` when a subscription lapses, so
      counting type='PRO' alone also counted expired ones; those are FREE in practice and
      are reported as "expired" instead.
    - Bot add/remove history comes from two places: chats the bot is in NOW
      (all_groups/all_channels.date_bot_add) and chats it already left (all_chats_bot_log).
    - A group is "active" in a window if someone ran a command in it (command_log) or an event
      was created/closed there. Commands typed in a DM can't be tied to a hub, so they count
      toward the top commands but not toward any group.
    - Event counts follow /stats: an event belongs to the period of its created_date.
    """
    now = now or datetime.now()
    d30 = now - timedelta(days=30)

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT chat_id, chat_name, type, subs_date_end, date_bot_add, role FROM all_groups")
        groups = cursor.fetchall()
        cursor.execute("SELECT date_bot_add, role FROM all_channels")
        channels = cursor.fetchall()
        cursor.execute("SELECT date_bot_add, date_bot_remove FROM all_chats_bot_log")
        log_rows = cursor.fetchall()
        cursor.execute("SELECT event_id, chat_id, event_status, created_date, closed_date FROM events")
        events = cursor.fetchall()
        cursor.execute(
            "SELECT chat_id, command, timestamp FROM command_log WHERE substr(timestamp, 7, 4) >= ?",
            ("%04d" % d30.year,),
        )
        command_rows = cursor.fetchall()
        attendance = _event_attendance(cursor, [e[0] for e in events if e[2] == 2])
        outbox_waiting = cursor.execute("SELECT COUNT(*) FROM actions_outbox").fetchone()[0]
        form_links, form_done = cursor.execute(
            "SELECT COALESCE(SUM(kind != 'session'), 0), COALESCE(SUM(status IN ('answered', 'done')), 0) FROM join_form_links").fetchone()

    subs = _owner_subscription_stats(groups, now)
    stats = {
        "groups_total": len(groups),
        "channels_total": len(channels),
        "groups_admin": sum(1 for g in groups if g[5] == "ADMIN"),
        "channels_admin": sum(1 for c in channels if c[1] == "ADMIN"),
        "groups_pro": len(subs["active_pro"]),
        "groups_free": len(groups) - len(subs["active_pro"]),
        "expiring7": subs["expiring7"], "expiring30": subs["expiring30"], "expired30": subs["expired30"],
    }
    stats.update(_owner_growth_stats(groups, channels, log_rows, now))
    stats.update(_owner_activity_stats(groups, subs["active_pro"], command_rows, events, attendance, now))
    stats["pro_pct"] = int(round(stats["groups_pro"] * 100.0 / len(groups))) if groups else 0
    stats["events_per_active30"] = round(stats["events_created30"] / stats["active30"], 1) if stats["active30"] else 0
    stats["outbox_waiting"] = outbox_waiting
    stats["form_links"], stats["form_done"] = form_links, int(form_done)
    return stats


def _build_owner_stats_text(s: dict) -> str:
    E = escape_markdown
    lines = [
        f"{ICON_STATS} *Bot\\-wide Stats*",
        "",
        E(f"Groups: {s['groups_total']} (bot is admin in {s['groups_admin']})"),
        E(f"Channels: {s['channels_total']} (bot is admin in {s['channels_admin']})"),
        "",
        E(f"Groups FREE: {s['groups_free']} · PRO: {s['groups_pro']} ({s['pro_pct']}% PRO)"),
        "",
        "💳 *PRO subscriptions*",
        E(f"Expiring within 7 days: {s['expiring7']}"),
        E(f"Expiring within 30 days: {s['expiring30']}"),
        E(f"Expired in the last 30 days: {s['expired30']}"),
        "",
        "📈 *Growth*",
        E(f"Bot added: 7d {s['added7']} · 30d {s['added30']}"),
        E(f"Bot removed: 7d {s['removed7']} · 30d {s['removed30']}"),
        E(f"Net: 7d {s['added7'] - s['removed7']:+d} · 30d {s['added30'] - s['removed30']:+d}"),
        "",
        "🔥 *Activity*",
        E(f"Active groups: 7d {s['active7']} · 30d {s['active30']} · dormant {s['dormant']}"),
        E(f"Events, all time: {s['events_created']} created · {s['events_closed']} closed"),
        E(f"Events, 30d: {s['events_created30']} created · {s['events_closed30']} closed"),
        E(f"People served: {s['served']} (30d: {s['served30']})"),
        E(f"Events per active group (30d): {_fmt_stat_number(s['events_per_active30'])}"),
        "",
        "🛠 *Health*",
        E(f"Actions rows waiting for the sheet: {s['outbox_waiting']}"),
        E(f"Join form links: {s['form_links']} created · {s['form_done']} answered"),
        "",
        E("Top commands (30d):" if s["top_commands"] else "Top commands (30d): none"),
    ]
    for i, (cmd, n) in enumerate(s["top_commands"], 1):
        lines.append(E(f"{i}. /{cmd} - {n}"))
    lines += ["", E("Top groups (30d):" if s["top_groups"] else "Top groups (30d): none")]
    for i, (name, cmds, evs, tier) in enumerate(s["top_groups"], 1):
        lines.append(E(f"{i}. {name[:28]} - {cmds} commands, {evs} events ({tier})"))
    return "\n".join(lines)


def _compute_stats(chat_id: str, period: str = "all", window=None):
    """
    Shared by /stats and its Users-view callback. Returns
    (events_amount, events_closed, total_members, average_members).

    Period filtering uses events.created_date (a real DB column since
    v4.3.8, DD.MM.YYYY HH:MM:SS.fff via now2ddmmyy() - NOT a format
    that sorts correctly as a raw SQL string, so filtering happens in
    Python after parsing each row's own created_date). An event with
    no created_date at all (created before that column existed) is
    excluded from any specific period - there's no way to know when
    it actually happened - but always included in "all".
    """
    events_amount, closed_event_ids = _closed_event_ids_for_period(chat_id, period, window)
    events_closed = len(closed_event_ids)

    with get_connection() as conn:
        cursor = conn.cursor()
        # Single unified query per event_id (no chat_id filter within
        # event_users) - a closed event has already gone through Save &
        # Close, which migrates the master hub's own contribution into
        # event_users too (chat_id=main_chat_id), the same as any child
        # chat's. Summing a separate master-only count on top of this
        # would double-count anyone already represented there.
        total_members = 0
        for event_id in closed_event_ids:
            cursor.execute(
                "SELECT status, guests FROM event_users WHERE event_id = ?",
                (event_id,),
            )
            rows = cursor.fetchall()
            if rows:
                going_count = sum(1 for status, guests in rows if status == "going")
                guests_total = sum(guests for status, guests in rows)
                total_members += going_count + guests_total

    average_members = round(total_members / events_closed, 1) if events_closed > 0 else 0
    return events_amount, events_closed, total_members, average_members


def _compute_top_users(chat_id: str, period: str = "all", top_n: int = 3):
    """
    Returns (top_by_attendance, top_by_total, top_by_average) - each a
    list of up to top_n (display_name, value) tuples, sorted
    descending. top_by_attendance ranks by raw count of closed events
    attended (going status) in the period, regardless of guests.
    top_by_total ranks by SUM of guests invited across those events;
    top_by_average ranks by that same sum divided by events attended,
    so someone who came to 1 event with 5 guests doesn't automatically
    outrank someone who consistently brings 3 guests to 10 events on
    the "average" list, while still surfacing on the "total" list.
    """
    _, closed_event_ids = _closed_event_ids_for_period(chat_id, period)

    # user_id -> [guests_total, events_attended, username, first_name, last_name, seen_chat_id]
    per_user = {}
    with get_connection() as conn:
        cursor = conn.cursor()
        for event_id in closed_event_ids:
            cursor.execute(
                "SELECT user_id, username, first_name, last_name, guests, chat_id FROM event_users "
                "WHERE event_id = ? AND status = 'going'",
                (event_id,),
            )
            for user_id, username, first_name, last_name, guests, seen_chat_id in cursor.fetchall():
                if not user_id:
                    continue
                entry = per_user.setdefault(user_id, [0, 0, username, first_name, last_name, seen_chat_id])
                entry[0] += guests or 0
                entry[1] += 1
                # Prefer a row that actually has a name over an earlier
                # one that didn't (data quality varies row to row) -
                # and remember THAT row's own chat_id alongside it, so
                # a get_display_name fallback lookup (chat-scoped)
                # matches wherever this person is genuinely tracked,
                # not necessarily the hub - they may only ever appear
                # in a monitored/shared CHILD chat's own participant list.
                if not entry[2] and username:
                    entry[2] = username
                if not entry[3] and first_name:
                    entry[3] = first_name
                    entry[5] = seen_chat_id
                if not entry[4] and last_name:
                    entry[4] = last_name

    def _display(user_id, entry):
        _, _, username, first_name, last_name, seen_chat_id = entry
        if first_name:
            name = f"{first_name} {last_name}".strip() if last_name else first_name
        else:
            name = username or f"user{user_id}"
        return _mention_link(
            seen_chat_id or chat_id, username or name, user_id,
            display_name_override=name if first_name else None,
        )

    by_attendance = sorted(per_user.items(), key=lambda kv: kv[1][1], reverse=True)[:top_n]
    top_by_attendance = [(_display(uid, e), e[1]) for uid, e in by_attendance if e[1] > 0]

    by_total = sorted(per_user.items(), key=lambda kv: kv[1][0], reverse=True)[:top_n]
    top_by_total = [(_display(uid, e), e[0]) for uid, e in by_total if e[0] > 0]

    by_avg = sorted(per_user.items(), key=lambda kv: kv[1][0] / kv[1][1], reverse=True)[:top_n]
    top_by_average = [(_display(uid, e), round(e[0] / e[1], 1)) for uid, e in by_avg if e[0] > 0]

    return top_by_attendance, top_by_total, top_by_average


def _attendee_counts(chat_id: str, period: str = "all"):
    """(unique people who attended at least once, how many of them came to two or more closed events)."""
    _, closed_event_ids = _closed_event_ids_for_period(chat_id, period)
    closed_event_ids = list(closed_event_ids)
    per_person = Counter()
    with get_connection() as conn:
        cursor = conn.cursor()
        for start in range(0, len(closed_event_ids), 500):
            chunk = closed_event_ids[start:start + 500]
            marks = ",".join("?" * len(chunk))
            cursor.execute(
                f"SELECT user_id, COUNT(DISTINCT event_id) FROM event_users "
                f"WHERE status = 'going' AND event_id IN ({marks}) GROUP BY user_id", chunk
            )
            for user_id, n in cursor.fetchall():
                if user_id:
                    per_person[str(user_id)] += n
    return len(per_person), sum(1 for n in per_person.values() if n >= 2)


def _count_unique_attendees(chat_id: str, period: str = "all") -> int:
    """
    How many DIFFERENT people attended (status 'going') at least one closed event of this hub in the period -
    the same population the Users screen's top lists come from: event_users rows of the period's closed events,
    in the hub and in every chat the event was shared to. Someone who came to ten events counts once. Guests
    are not people the bot knows, so they are not counted; kicked / not-going people did not attend.
    """
    _, closed_event_ids = _closed_event_ids_for_period(chat_id, period)
    closed_event_ids = list(closed_event_ids)
    people = set()
    with get_connection() as conn:
        cursor = conn.cursor()
        for start in range(0, len(closed_event_ids), 500):            # SQLite caps the number of ? in one query
            chunk = closed_event_ids[start:start + 500]
            marks = ",".join("?" * len(chunk))
            cursor.execute(
                f"SELECT DISTINCT user_id FROM event_users WHERE status = 'going' AND event_id IN ({marks})", chunk
            )
            people.update(str(row[0]) for row in cursor.fetchall() if row[0])
    return len(people)


def _build_top_users_text(chat_id: str, period: str, group_name: str = None) -> str:
    top_by_attendance, top_by_total, top_by_average = _compute_top_users(chat_id, period)

    header = f"{ICON_STATS} *Top Users for {escape_markdown(group_name)}*" if group_name else f"{ICON_STATS} *Top Users*"
    period_label = escape_markdown(_stats_period_label(period))

    def _section(title, rows, unit_label):
        if not rows:
            return f"*{title}*\n_No data for this period_"
        lines = [f"*{title}*"]
        for i, (name, value) in enumerate(rows, start=1):
            value_text = str(value).replace(".", "\\.")
            label = unit_label
            if value == 1 and unit_label.endswith("s") and "/" not in unit_label:
                label = unit_label[:-1]
            lines.append(f"{i}\\. {name} \\- {value_text} {label}")
        return "\n".join(lines)

    attendance_section = _section("Most events attended", top_by_attendance, "events")
    total_section = _section("Most guests invited \\(total\\)", top_by_total, "guests")
    average_section = _section("Most guests invited \\(average per event\\)", top_by_average, "guests/event")

    unique_attendees = _count_unique_attendees(chat_id, period)

    return (
        f"{header}\n"
        f"_{period_label}_\n\n"
        f"👥 *Unique attendees:* {unique_attendees}\n\n"
        f"{attendance_section}\n\n"
        f"{total_section}\n\n"
        f"{average_section}"
    )


STATS_DISTRIBUTION_PAGE_SIZE = 5


def _stats_keyboard(chat_id: str, period: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("👥 Users", callback_data=f"statsusers_{chat_id}:{period}"),
        InlineKeyboardButton("📊 Distribution", callback_data=f"statsdist_{chat_id}:{period}:0"),
    ]])


def _top_users_keyboard(chat_id: str, period: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔙 Back to Stats", callback_data=f"statsback_{chat_id}:{period}"),
    ]])


def _compute_distribution(hub_chat_id: str, period: str):
    """
    Returns a list of dicts, one per chat_id (the hub itself plus every
    child chat an event was shared to) that had at least one total
    member across every closed event in the period:
        {"chat_id", "chat_name", "events_shared", "total", "average", "max", "min"}
    Sorted with the hub itself always first, then by events_shared
    descending. "Events shared" counts every closed event in the
    period that was posted to this chat_id (hub or event_shares),
    regardless of whether anyone from there actually attended -
    "total/average/max/min" are computed only from event_users rows
    that exist for that (event, chat_id) pair.
    """
    _, closed_event_ids = _closed_event_ids_for_period(hub_chat_id, period)

    # chat_id -> {"events_shared": int, "member_counts": [int, ...]}
    per_chat = {}
    with get_connection() as conn:
        cursor = conn.cursor()
        for event_id in closed_event_ids:
            cursor.execute("SELECT chat_id FROM event_shares WHERE event_id = ?", (event_id,))
            share_chat_ids = [hub_chat_id] + [r[0] for r in cursor.fetchall()]

            for share_chat_id in share_chat_ids:
                entry = per_chat.setdefault(share_chat_id, {"events_shared": 0, "member_counts": []})
                entry["events_shared"] += 1

                cursor.execute(
                    "SELECT status, guests FROM event_users WHERE event_id = ? AND chat_id = ?",
                    (event_id, share_chat_id),
                )
                rows = cursor.fetchall()
                going_count = sum(1 for status, guests in rows if status == "going")
                guests_total = sum(guests or 0 for _, guests in rows)
                entry["member_counts"].append(going_count + guests_total)

        results = []
        for share_chat_id, entry in per_chat.items():
            total = sum(entry["member_counts"])
            if total <= 0:
                continue  # "хоть 1" - skip chats with zero total participation
            if share_chat_id == hub_chat_id:
                cursor.execute("SELECT chat_name FROM all_groups WHERE chat_id = ?", (hub_chat_id,))
            else:
                cursor.execute("SELECT chat_name FROM hub_chats WHERE chat_id = ?", (share_chat_id,))
            row = cursor.fetchone()
            chat_name = row[0] if row and row[0] else share_chat_id

            results.append({
                "chat_id": share_chat_id,
                "chat_name": chat_name,
                "events_shared": entry["events_shared"],
                "total": total,
                "average": round(total / len(entry["member_counts"]), 1),
                "max": max(entry["member_counts"]),
                "min": min(entry["member_counts"]),
            })

    results.sort(key=lambda r: (r["chat_id"] != hub_chat_id, -r["events_shared"]))
    return results


def _build_distribution_text(hub_chat_id: str, period: str, page: int, group_name: str = None):
    """Returns (text, total_pages, clamped_page)."""
    rows = _compute_distribution(hub_chat_id, period)

    header = f"{ICON_STATS} *Distribution for {escape_markdown(group_name)}*" if group_name else f"{ICON_STATS} *Distribution*"
    period_label = escape_markdown(_stats_period_label(period))

    if not rows:
        text = f"{header}\n_{period_label}_\n\n_No data for this period_"
        return text, 1, 0

    total_pages = max(1, (len(rows) + STATS_DISTRIBUTION_PAGE_SIZE - 1) // STATS_DISTRIBUTION_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    page_rows = rows[page * STATS_DISTRIBUTION_PAGE_SIZE:(page + 1) * STATS_DISTRIBUTION_PAGE_SIZE]

    blocks = []
    for r in page_rows:
        average_text = str(r["average"]).replace(".", "\\.")
        events_label = "Total events" if r["chat_id"] == hub_chat_id else "Events shared"
        blocks.append(
            f"*{escape_markdown(r['chat_name'])}*\n"
            f"{events_label}: {r['events_shared']}\n"
            f"Total event members amount: {r['total']}\n"
            f"Average event members amount: {average_text}\n"
            f"Max event members amount: {r['max']}\n"
            f"Min event members amount: {r['min']}"
        )

    text = f"{header}\n_{period_label}_\n\n" + "\n\n".join(blocks)
    return text, total_pages, page


def _distribution_keyboard(chat_id: str, period: str, page: int, total_pages: int) -> InlineKeyboardMarkup:
    rows = []
    if total_pages > 1:
        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"statsdist_{chat_id}:{period}:{page - 1}"))
        nav_row.append(InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="noop"))
        if page < total_pages - 1:
            nav_row.append(InlineKeyboardButton("Next ➡️", callback_data=f"statsdist_{chat_id}:{period}:{page + 1}"))
        rows.append(nav_row)
    rows.append([InlineKeyboardButton("🔙 Back to Stats", callback_data=f"statsback_{chat_id}:{period}")])
    return InlineKeyboardMarkup(rows)


def _build_stats_text(chat_id: str, period: str, group_name: str = None) -> str:
    events_amount, events_closed, total_members, average_members = _compute_stats(chat_id, period)
    b = _compute_event_breakdown(chat_id, period)
    E = escape_markdown

    header = f"{ICON_STATS} *Event Stats for {E(group_name)}*" if group_name else f"{ICON_STATS} *Event Stats*"
    period_label = E(_stats_period_label(period))

    closed_line = f"Events closed: {events_closed}"
    if b["completed_pct"] is not None:
        closed_line += f" ({b['completed_pct']}% completed)"
    lines = [
        E(f"Events created: {events_amount}"),
        E(closed_line),
        E(f"Events cancelled: {b['cancelled']}"),
        E(f"Events open now: {b['open']}"),
        E(f"Attendance, total (going + guests): {total_members}"),
        E(f"Attendance, average per event: {average_members}"),
    ]
    unique, returning = _attendee_counts(chat_id, period)
    if unique:
        lines.append(E(f"Unique people: {unique} ({int(round(returning * 100.0 / unique))}% came more than once)"))
    if b["headcount"] > 0:
        lines.append(E(f"Guests: {b['guests_pct']}% of attendance ({b['guests']})"))
    lines.append(E(f"Not going answers: {b['notgoing']}"))
    window = _previous_period_window(period)
    if window is not None:
        prev_created, _prev_closed, prev_total, _avg = _compute_stats(chat_id, period, window)
        if prev_created or prev_total:
            lines.append(E(f"Against the period before: events {events_amount - prev_created:+d}, attendance "
                           f"{total_members - prev_total:+d} (was {prev_created} events, {prev_total} attendance)"))

    lim = b["limited"]
    if lim:
        spots = f"{_fmt_stat_number(lim['avg_headcount'])} of {_fmt_stat_number(lim['avg_limit'])} spots"
        lines += [
            "",
            E(f"Events with a limit: {lim['events']} (avg fill {lim['avg_fill_pct']}%, {spots})"),
            E(f"Hit the limit: {lim['hit_limit']} of {lim['events']}"),
            E(f"Waitlist: {lim['waitlist_joined']} joined, {lim['waitlist_waiting']} still waiting at close"),
        ]
    return f"{header}\n_{period_label}_\n\n" + "\n".join(lines)


@register_hub_command("stats")
async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Shows event activity stats for THIS hub group: how many events have
    ever been created, how many were closed (Save & Close Event), and the
    total/average headcount (going + guests) across every closed event.
    PRO-gated (the "stats" feature) - a quick usage snapshot, not tied to
    any single event.

    Period: /stats [period] where period is "<number><unit>" - d(ays)
    1-99999, w(eeks) 1-9999, m(onths) 1-999, y(ears) 1-99 - or omitted/
    "all" for no filter (e.g. /stats 30d, /stats 2y). A "Users" button
    under the reply shows the same period's top-3 guest-inviters (see
    stats_users_callback_handler) without re-running the command.

    /stats -o | -owner - owner-only, bypasses everything above entirely: a
    bot-wide report (how many groups/channels the bot is in, with/
    without admin rights, the FREE/PRO split, PRO expiries, growth/churn, activity and
    top commands/groups) rather than any single hub's own activity.
    """
    if context.args and context.args[0] in ("-o", "-owner"):
        if not await require_owner(update, OWNER_USER_IDS):
            return
        text = _build_owner_stats_text(_compute_owner_stats())
        await update.message.reply_text(text, parse_mode="MarkdownV2")
        return

    chat_id = await resolve_hub_chat_id(update, context, "stats", override_chat_id)
    if chat_id is None:
        return

    if not await require_premium(update, "Event stats", chat_id=chat_id):
        return

    period_arg = context.args[0] if context.args else None
    period, error = _parse_stats_period(period_arg)
    if error:
        await update.message.reply_text(error, parse_mode="MarkdownV2")
        return

    is_dm = update.effective_chat.type == "private"
    group_name = None
    if is_dm:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT chat_name FROM all_groups WHERE chat_id = ?", (chat_id,))
            row = cursor.fetchone()
            group_name = row[0] if row and row[0] else chat_id

    text = _build_stats_text(chat_id, period, group_name)
    await update.message.reply_text(
        text, parse_mode="MarkdownV2", reply_markup=_stats_keyboard(chat_id, period)
    )


async def _stats_group_name(chat_id: str, is_dm: bool):
    if not is_dm:
        return None
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT chat_name FROM all_groups WHERE chat_id = ?", (chat_id,))
        row = cursor.fetchone()
        return row[0] if row and row[0] else chat_id


async def stats_users_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles the "👥 Users" button under /stats (statsusers_<chat_id>:<period>) -
    switches the SAME message to show the period's top-3 guest-inviters."""
    query = update.callback_query
    await query.answer()

    chat_id, period = query.data.split("_", 1)[1].split(":", 1)
    period, error = _parse_stats_period(period)
    if error:
        return

    if not await is_real_admin(context.bot, chat_id, update.effective_user, message=query.message):
        await query.answer("⛔ Admins only.", show_alert=True)
        return
    if not await require_premium(update, "Event stats", chat_id=chat_id):
        return

    group_name = await _stats_group_name(chat_id, query.message.chat.type == "private")
    text = _build_top_users_text(chat_id, period, group_name)
    await query.edit_message_text(
        text, parse_mode="MarkdownV2", reply_markup=_top_users_keyboard(chat_id, period)
    )


async def stats_distribution_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles the "📊 Distribution" button and its Prev/Next pagination
    (statsdist_<chat_id>:<period>:<page>) - per-chat breakdown of event
    members for every chat_id (hub or shared child) with at least one
    total member in the period."""
    query = update.callback_query
    await query.answer()

    chat_id, period, page_raw = query.data.split("_", 1)[1].split(":")
    period, error = _parse_stats_period(period)
    if error:
        return
    try:
        page = int(page_raw)
    except ValueError:
        page = 0

    if not await is_real_admin(context.bot, chat_id, update.effective_user, message=query.message):
        await query.answer("⛔ Admins only.", show_alert=True)
        return
    if not await require_premium(update, "Event stats", chat_id=chat_id):
        return

    group_name = await _stats_group_name(chat_id, query.message.chat.type == "private")
    text, total_pages, clamped_page = _build_distribution_text(chat_id, period, page, group_name)
    await query.edit_message_text(
        text, parse_mode="MarkdownV2",
        reply_markup=_distribution_keyboard(chat_id, period, clamped_page, total_pages),
    )


async def stats_back_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles the "🔙 Back to Stats" button under the Users view (statsback_<chat_id>:<period>)."""
    query = update.callback_query
    await query.answer()

    chat_id, period = query.data.split("_", 1)[1].split(":", 1)
    period, error = _parse_stats_period(period)
    if error:
        return

    if not await is_real_admin(context.bot, chat_id, update.effective_user, message=query.message):
        await query.answer("⛔ Admins only.", show_alert=True)
        return
    if not await require_premium(update, "Event stats", chat_id=chat_id):
        return

    group_name = await _stats_group_name(chat_id, query.message.chat.type == "private")
    text = _build_stats_text(chat_id, period, group_name)
    await query.edit_message_text(
        text, parse_mode="MarkdownV2", reply_markup=_stats_keyboard(chat_id, period)
    )
