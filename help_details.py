"""
`/help <command>` - the long description of one command (the /help sections only carry a short line each, so the screens
stay readable). The texts are plain text; `build_command_detail` escapes them for MarkdownV2.
"""
from utils import escape_markdown

# name -> (usage line, who may use it / tier, description)
COMMAND_DETAILS = {
    "joinform": (
        "/joinform [@form] [forms|new|drop|lang|list|add|edit|remove|reorder|preview|retranslate|answers]",
        "group admins; PRO feature join_form",
        "The group's join forms: up to 5 named forms (the first is called default), up to 4 questions each, answered with the bot BEFORE joining.\n\n"
        "/joinform forms - the group's forms; /joinform new <name>, /joinform drop <name>\n"
        "/joinform @name <subcommand> - works on that form (not needed while the group has one form)\n"
        "/joinform lang uk|en|es - the language you write the questions in (set it first, per form)\n"
        "/joinform add \"Question\" - a free-text question\n"
        "/joinform add \"Question\" yes;no;maybe - answered with buttons (2-8 choices separated by ;)\n"
        "/joinform edit <n> \"New text\", /joinform remove <n>, /joinform reorder <n> <m>\n"
        "/joinform list - the form as stored; /joinform preview [uk|en|es] - what a person sees, translated\n"
        "/joinform retranslate - make the translations again\n"
        "/joinform answers [n] - the latest n (default 5, at most 15) filled-in forms (of one form with @name)\n\n"
        "The person picks Ukrainian, English or Spanish and reads the questions translated in a friendly way (Gemini, see "
        "/geminimodel); answers are stored in the language the questions were written in. Without GEMINI_API_KEY the "
        "questions are shown as written."
    ),
    "joinlink": (
        "/joinlink main|alias|chat id [-form name]   |   /joinlink -open [-form name] [-max N]   |   /joinlink list   |   /joinlink revoke <token>",
        "group admins; PRO feature join_form",
        "Two kinds of link t.me/<bot>?start=jf_<token>.\n\n"
        "ONE-TIME (/joinlink child): whoever opens it first answers the questions in a DM and then gets a one-time invitation "
        "(valid 72 hours) to the chat you named. A failed invitation keeps the answers, tells the admin and is retried when the link is opened again.\n\n"
        "SHARED (/joinlink -open): post it anywhere; everybody fills the form in once each and is thanked - nobody is invited. "
        "Somebody who has already filled that form in is told so. -max N closes it after N people.\n\n"
        "-form name picks the form (default otherwise). /joinlink list shows the latest links and their state; "
        "/joinlink revoke closes a link for new people."
    ),
    "hideability": (
        "/hideability [on|off]   |   /hideability -g|-ng|-w|-sg|-sng|-sw show|hide",
        "group admins; the -g... flags are owner-only",
        "Makes the lists of the group's event posts (Going, Not Going, Waitlist) collapsible with a tap, on your own screen. "
        "Off brings back plain posts. No argument shows the current state and how each list starts.\n\n"
        "Owners can set how each list starts, the same for every group: -g Going, -ng Not Going, -w Waitlist, and -sg / -sng / "
        "-sw the same lists in shared posts; show = starts open, hide = starts folded. By default Going starts open and "
        "the rest folded."
    ),
    "reopen": (
        "/reopen [on|off|name or id]",
        "owners (or admins, if an owner opened the feature up with /updatefeature)",
        "Puts a closed or canceled event back to open. /reopen on shows a 🔓 Reopen button under the group's recent closed or "
        "canceled events (pressing one is owners-only), /reopen off hides them. With a name or an event ID the event is "
        "reopened right away - for one too old to carry a button. Only one event of a group can be open at a time. "
        "No argument shows the current state."
    ),
    "deleteevent": (
        "/deleteevent [name or id]",
        "admins (any event) or the event's creator; feature deleteevent",
        "Permanently deletes one event: the database rows, its Google Sheet rows and all its posts - always after a "
        "confirmation. No argument lists the latest events to pick from; with part of the name or the event ID it goes "
        "straight to the confirmation. Owners can open it to other tiers with /updatefeature deleteevent -minlevel pro|free."
    ),
    "stats": (
        "/stats [period]   |   /stats -o",
        "admins of a PRO group; -o is owner-only",
        "Event activity of this group: events created, closed (% completed), cancelled, open now, attendance (going + guests) "
        "total and average per event, unique people and the share who came more than once, guest share, not-going answers, and "
        "for events with a -limit the average fill, how many hit the limit and the waitlist. period is <number><unit> with "
        "d/w/m/y (30d, 6m, 2y) or omitted for all time; a period also shows the change against the period before it.\n\n"
        "The 👥 Users and 📊 Distribution buttons open the top attendees/guests and a per-chat breakdown.\n"
        "/stats -o (owners) is the bot-wide report: groups and channels, FREE/PRO, expiring subscriptions, growth, activity, "
        "top commands and groups, and health (waiting Actions rows, join form use)."
    ),
    "refreshusers": (
        "/refreshusers [-all [-d]]",
        "group admins; -all is a PRO feature (monitoring)",
        "Syncs the tracked user list and the Google Sheets Users tab with the real chat membership and removes users that no "
        "longer exist or cannot be checked, for THIS group. -all does the same for every monitored chat under it too (slower). "
        "-d (-detailed, only with -all) reports every chat as 'Chatname: joined N, left M'."
    ),
    "events": (
        "/events [open]",
        "group admins",
        "The latest 10 events of the group with their status (open, verification, closed, canceled), date and event ID - the ID "
        "that /deleteevent, /reopen and the Sheets tabs use. /events open lists only the open ones."
    ),
    "forgetuser": (
        "/forgetuser <numeric user id>",
        "group admins",
        "Erases one person's data from this group (for when someone asks to be forgotten): their rows in the rosters of the "
        "group's events, their join-form answers and links, and their entry in the tracked users. After a confirmation. "
        "The events stay, but their headcounts shrink by that person. Google Sheets are NOT touched - remove the "
        "EventUsers / Users / JoinForm rows there by hand. Find the id with /listusers or /userid."
    ),
}


def build_command_detail(name: str):
    """The MarkdownV2 text of /help <name>, or None when there is no long description for it."""
    entry = COMMAND_DETAILS.get((name or "").strip().lstrip("/").lower())
    if entry is None:
        return None
    usage, who, description = entry
    return (f"*{escape_markdown(usage)}*\n_{escape_markdown('Who: ' + who)}_\n\n{escape_markdown(description)}")
