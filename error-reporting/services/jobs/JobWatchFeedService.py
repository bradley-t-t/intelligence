"""Job Watch's sources for data that should keep arriving: live feeds, stored chat turns and live visitor counts."""
import datetime
import re

from JobWatchConfig import NOW
from JobWatchReadService import Unreadable, management_token, rest, sql
from JobWatchTextUtility import clean_error, local, span, tally, when
from JobWatchTicketService import finding, judged_since


def feeds(conf, notes):
    """A live feed whose newest reading is older than `stale_minutes` inside the hours it must be live. Each
    entry names a Supabase row holding when each part of the feed last wrote, so a feed that stops (a browser
    closed, a tab signed out) is a ticket within the hour rather than something the owner finds."""
    import zoneinfo
    token = management_token()
    results, unread, read = [], [], 0
    for feed in conf:
        zone = zoneinfo.ZoneInfo(feed["zone"])
        here = NOW.astimezone(zone)
        start, end = (datetime.datetime.combine(here.date(), datetime.time.fromisoformat(t), zone)
                      for t in (feed["from"], feed["until"]))
        if not start <= here < end:
            notes.append("feeds: %s not read, outside %s to %s %s" % (feed["name"], feed["from"], feed["until"], feed["zone"]))
            continue
        columns = list(feed["stamps"]) + [c for pair in feed.get("status", {}).items() for c in pair]
        try:
            rows = sql(token, feed["project"], "select %s from %s where %s"
                       % (", ".join(columns), feed["table"], feed["where"]))
        except Unreadable as error:
            unread.append("%s (%s)" % (feed["name"], error))
            continue
        if not rows:
            unread.append("%s (no row in %s where %s)" % (feed["name"], feed["table"], feed["where"]))
            continue
        read += 1
        row, limit = rows[0], datetime.timedelta(minutes=feed["stale_minutes"])
        # A part counts from when the hours began, so a feed that never wrote today reads as stale once
        # `stale_minutes` have passed since the start, not from a reading left over from yesterday.
        # A failing part still moves its stamp (an error or a sign-in screen is written with it), so a part
        # is fresh only when its status column, named in `stamp_status`, reads one of `live_values` too. A
        # quiet day with no loads is still a live reading, so a plant holiday is not a fault.
        stale, down = [], []
        live_values = set(feed.get("live_values", ["live"]))
        for column, part in feed["stamps"].items():
            last = when(row[column]) if row.get(column) else None
            status = feed.get("stamp_status", {}).get(column)
            if status and row.get(status) not in live_values:
                down.append((part, status, row.get(status)))
            elif NOW - max(last or start, start) > limit:
                stale.append((part, column, last))
        if not stale and not down:
            continue
        facts = ["Its %s readings last arrived %s (`%s.%s`), more than %d minutes ago inside the hours it must be live."
                 % (part, ("%s, %s ago" % (local(last), span((NOW - last).total_seconds()))) if last else "never",
                    feed["table"], column, feed["stale_minutes"]) for part, column, last in stale]
        facts += ["Its %s part reads `%s` in `%s.%s`, not live, so its stamp moving is not a reading."
                  % (part, value, feed["table"], status) for part, status, value in down]
        for status, detail in feed.get("status", {}).items():
            facts.append("`%s` reads `%s`%s." % (status, row.get(status),
                                                 (", detail: `%s`" % clean_error(row[detail])) if row.get(detail) else ""))
        what = ["no %s reading for over %d minutes" % (" or ".join(p for p, _, _ in stale), feed["stale_minutes"])] if stale else []
        what += ["%s reads %s" % (part, value) for part, _, value in down]
        results.append(finding(feed["key"], "%s stopped: %s" % (feed["name"], "; ".join(what)),
                               feed["purpose"], facts, feed["links"]))
    notes.append("feeds: %d read, %d stale" % (read, len(results)))
    if unread:
        raise Unreadable("feeds could not read %s" % "; ".join(unread), results)
    return results


def live_chat(conf, notes):
    """A taylorurl.com chat turn whose messages were never stored. The site's caps per caller and per day count
    the visitor rows in `live_chat_messages`, so a turn that is not stored is a turn the caps never count."""
    # The site raises a chat's `last_at` just before it inserts that turn's two messages, so each chat touched
    # since the floor should hold a visitor row from that moment on.
    key = "live-chat-unrecorded"
    floor, _, _ = judged_since(key, conf["window_hours"])
    slack = datetime.timedelta(seconds=conf["slack_seconds"])
    stamp = lambda moment: moment.strftime("%Y-%m-%dT%H:%M:%SZ")   # noqa: E731
    chats = rest(conf["project"], "live_chat_sessions", "select=id,last_at&last_at=gte.%s&limit=1000" % stamp(floor))
    rows = rest(conf["project"], "live_chat_messages", "select=session_id,created_at&role=eq.visitor"
                "&created_at=gte.%s&limit=5000" % stamp(floor - slack))
    newest = {}
    for row in rows or []:
        moment = when(row["created_at"])
        newest[row["session_id"]] = max(moment, newest.get(row["session_id"], moment))
    settled = [c for c in chats or [] if when(c["last_at"]) < NOW - slack]
    lost = [c for c in settled if c["id"] not in newest or newest[c["id"]] < when(c["last_at"]) - slack]
    notes.append("live chat: %d chats since %s, %d with their last turn unstored"
                 % (len(settled), local(floor), len(lost)))
    if not lost:
        return []
    last = max(when(c["last_at"]) for c in lost)
    return [finding(key, "%s on taylorurl.com %s no stored messages, so the chat caps never counted %s"
                    % (tally(len(lost), "chat turn", "chat turns"), "has" if len(lost) == 1 else "have",
                       "it" if len(lost) == 1 else "them"),
                    "the live chat stores every turn's visitor and assistant messages, and its caps of messages "
                    "per caller and per day count those rows", [
                        "%s touched since %s, whose `last_at` was raised for a turn, %s no visitor row in "
                        "`live_chat_messages` from that turn on." % (tally(len(lost), "chat", "chats"), local(floor),
                                                                    "holds" if len(lost) == 1 else "hold"),
                        "The newest was at %s; chats: %s." % (local(last), ", ".join("`%s`" % c["id"] for c in lost[:5])),
                        "The site logs the refused insert as `live-chat: recording: <error>` in its Vercel function "
                        "log."],
                    ["`record()` in `api/live-chat.js` of TaylorURL/taylorurl-com, which writes the session and "
                     "then the two message rows",
                     "`countSince()` in the same file and `LIMITS` in `lib/utils/live-chat/LiveChatLimitUtility.js`",
                     "Tables `live_chat_sessions` and `live_chat_messages` in Supabase project `%s`" % conf["project"]])]


def live_sites(conf, notes):
    """A tracked site whose minute count of live visitors stays at zero for days, so the console's Live view
    reads a broken tracker as no visitors: people's page views logged while the count stayed zero, or nothing
    at all. A bot never pings presence, so bots count only toward the tracker sending anything."""
    seen, quiet = int(conf["events_days"]), int(conf["silent_days"])
    rows = sql(management_token(), conf["project"],
               "select s.name, s.id, (select max(at) from public.analytics_live_samples x where x.site_id = s.id "
               "and x.live > 0) as last_live, (select max(created_at) from public.analytics_events e where "
               "e.site_id = s.id and e.device_type is distinct from 'bot') as last_event, (select count(*) from "
               "public.analytics_events e where e.site_id = s.id and e.device_type is distinct from 'bot' and "
               "e.created_at > now() - interval '%d days') as events, (select max(created_at) from public.analytics_events e "
               "where e.site_id = s.id) as last_any from public.analytics_sites s where "
               "s.tracker_since is not null and s.tracker_since < now() - interval '%d days'" % (seen, quiet))
    results = []
    for row in rows:
        live = when(row["last_live"]) if row["last_live"] else None
        event = when(row["last_event"]) if row["last_event"] else None
        stale = lambda moment, days: moment is None or moment < NOW - datetime.timedelta(days=days)  # noqa: E731
        if int(row["events"]) >= int(conf["min_events"]) and stale(live, seen):
            why = ("%s logged in the last %d days while the live count stayed at zero"
                   % (tally(int(row["events"]), "page view by a person was", "page views by people were"), seen))
        elif stale(live, quiet) and stale(when(row["last_any"]) if row["last_any"] else None, quiet):
            why = "no page view at all, not even a bot's, and no live visitor in the last %d days" % quiet
        else:
            continue
        name = row["name"]
        key = "live-silent-%s" % re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        results.append(finding(key, "The console's live count for %s has stayed at zero: %s" % (name, why),
                               "a database job counts each tracked site's live visitors every minute for the "
                               "console's Live view", [
                                   "%s: %s." % (name, why[0].upper() + why[1:]),
                                   "Last minute with a live visitor: %s." % (local(live) if live else "never"),
                                   "Last page view by a person: %s." % (local(event) if event else "never"),
                                   "Either the site's tracker stopped sending, or its presence pings stopped while "
                                   "page views still arrive."],
                               ["Tables `analytics_events`, `analytics_presence` and `analytics_live_samples` "
                                "where `site_id = '%s'` in Supabase project `%s`" % (row["id"], conf["project"]),
                                "Function `analytics_live_people` and `api/analytics.js` of TaylorURL/taylorurl-com"]))
    notes.append("live sites: %d tracked, %d with the live count stuck at zero" % (len(rows), len(results)))
    return results
