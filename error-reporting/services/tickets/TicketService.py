#!/usr/bin/env python3
"""The work tickets the routines open and close, kept in a private table. Installed as `~/bin/tickets`.

    tickets issue list|view|create|edit|comment|close|reopen ...   the arguments `gh issue` takes
    tickets api [--method M] <path> [--input -] [--jq F]           the issue paths `gh api` takes

`--repo` is accepted and ignored: there is one queue. A ticket prints as `tickets/issues/<number>`.
`request(method, path, payload)` is the `api` form for a service that imports this file as `tickets`.
The table's address and key are in `~/.config/owner/tickets.json`, or the file $TICKETS_CONFIG names.
"""

import argparse
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, unquote, urlencode
from urllib.request import Request, urlopen

from TicketRecheckService import undated

CONFIG_PATH = os.environ.get("TICKETS_CONFIG") or os.path.expanduser("~/.config/owner/tickets.json")
LINK = "tickets/issues/%d"
PAGE = 1000
TIMEOUT = 20
READ_TRIES = 3
# Search words `gh` takes that change nothing here: one queue, and every row in it is a ticket.
IGNORED = {"is:issue", "is:ticket"}
FIELDS = {"number": "number", "title": "title", "body": "body", "createdAt": "created_at",
          "updatedAt": "updated_at", "closedAt": "closed_at"}
_config = {}


class TicketError(RuntimeError):
    """The table refused the call, or did not answer."""


def config():
    if not _config:
        try:
            with open(CONFIG_PATH) as handle:
                _config.update(json.load(handle))
        except (OSError, ValueError) as error:
            raise TicketError("the tickets config could not be read: %s" % error) from None
    return _config


def rest(method, path, payload=None, prefer=None):
    """One call to the table. Only a read is asked again, because a write may have landed."""
    held = config()
    headers = {"apikey": held["publishable_key"], "x-tickets-key": held["key"],
               "Content-Type": "application/json", "User-Agent": "tickets/1.0"}
    if prefer:
        headers["Prefer"] = prefer
    data = json.dumps(payload).encode() if payload is not None else None
    for attempt in range(1, READ_TRIES + 1):
        try:
            with urlopen(Request(held["url"] + "/rest/v1/" + path, data=data, method=method, headers=headers),
                         timeout=TIMEOUT) as response:
                return json.loads(response.read() or "null")
        except HTTPError as error:
            why, passing = "HTTP %d: %s" % (error.code, error.read().decode(errors="replace")[:300]), error.code >= 500
        except (URLError, OSError) as error:
            why, passing = str(error), True
        if method != "GET" or not passing or attempt == READ_TRIES:
            raise TicketError(why)
        time.sleep(attempt)


def stamp(text):
    """A table time in the form GitHub writes one."""
    if not text:
        return None
    moment = datetime.datetime.fromisoformat(re.sub(r"\.\d+", "", text.replace("Z", "+00:00")))
    return moment.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rows(filters, limit, order="created_at.desc"):
    """Tickets matching `filters`, in pages, since one answer is capped."""
    found = []
    while len(found) < limit:
        want = min(PAGE, limit - len(found))
        query = filters + [("order", order + ",number.desc"), ("limit", want), ("offset", len(found))]
        batch = rest("GET", "tickets?" + urlencode(query))
        found += batch
        if len(batch) < want:
            break
    return found


def comments(numbers):
    held = {number: [] for number in numbers}
    for start in range(0, len(numbers), 100):
        some, offset = numbers[start:start + 100], 0
        while True:
            batch = rest("GET", "ticket_comments?" + urlencode([
                ("ticket", "in.(%s)" % ",".join(map(str, some))), ("order", "created_at,id"),
                ("limit", PAGE), ("offset", offset)]))
            for row in batch:
                held[row["ticket"]].append(row)
            offset += len(batch)
            if len(batch) < PAGE:
                break
    return held


def one(number):
    found = rest("GET", "tickets?number=eq.%d" % int(number))
    if not found:
        raise TicketError("HTTP 404: no ticket #%d" % int(number))
    return found[0]


def quoted(values):
    return "{%s}" % ",".join('"%s"' % value.replace('"', "") for value in values)


def searched(text):
    """A `gh --search` string as table filters. A word it cannot read is refused, never ignored."""
    filters = []
    # A quoted phrase stays one word, and `in:title` turns every phrase from the title or body to the title.
    words = re.findall(r'-?[\w]+:"[^"]*"|"[^"]*"|\S+', text or "")
    title_only = "in:title" in words
    for word in words:
        if word in IGNORED or word == "in:title":
            continue
        match = re.fullmatch(r"(-?)label:(.+)", word)
        if match:
            labels = [part.strip('"') for part in match.group(2).split(",")]
            filters.append(("labels", ("not.ov." if match.group(1) else "ov.") + quoted(labels)))
            continue
        match = re.fullmatch(r"(created|updated|closed):(>=|<=|>|<)?(.+)", word)
        if match:
            sign = {">=": "gte", "<=": "lte", ">": "gt", "<": "lt", None: None}[match.group(2)]
            if sign is None:
                raise TicketError("search: %s needs one of > >= < <=" % word)
            day = match.group(3)
            # GitHub reads a bare day as the whole day, so "after it" starts when the day is over.
            if re.fullmatch(r"\d{4}-\d\d-\d\d", day) and sign in ("gt", "lte"):
                day = (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()
                sign = {"gt": "gte", "lte": "lt"}[sign]
            filters.append((match.group(1) + "_at", "%s.%s" % (sign, day)))
            continue
        match = re.fullmatch(r"state:(open|closed)|is:(open|closed)", word)
        if match:
            filters.append(("state", "eq." + (match.group(1) or match.group(2))))
            continue
        if re.match(r"-?[a-z]+:", word):
            raise TicketError("search: %s is not a word this queue knows" % word)
        # `*` is the wildcard in a filter, and a quote or a backslash inside one ends it early.
        phrase = re.sub(r'["\\*]', "", word)
        if title_only:
            filters.append(("title", "ilike.*%s*" % phrase))
        else:
            filters.append(("or", '(title.ilike."*%s*",body.ilike."*%s*")' % (phrase, phrase)))
    return filters


def shaped(row, fields, said):
    """A ticket under the names `gh issue --json` gives its fields."""
    out = {}
    for field in fields:
        if field in ("createdAt", "updatedAt", "closedAt"):
            out[field] = stamp(row[FIELDS[field]])
        elif field in FIELDS:
            out[field] = row[FIELDS[field]]
        elif field == "state":
            out[field] = row["state"].upper()
        elif field == "stateReason":
            out[field] = (row["state_reason"] or "").upper()
        elif field == "labels":
            out[field] = [{"name": name} for name in row["labels"]]
        elif field == "author":
            out[field] = {"login": row["author"]}
        elif field == "url":
            out[field] = LINK % row["number"]
        elif field == "comments":
            out[field] = [{"id": c["id"], "body": c["body"], "createdAt": stamp(c["created_at"]),
                           "author": {"login": c["author"]}} for c in said.get(row["number"], [])]
        else:
            raise TicketError("Unknown JSON field: %s" % field)
    return out


def as_api(row, count=0):
    """A ticket under the names GitHub's REST answer gives its fields."""
    return {"number": row["number"], "title": row["title"], "body": row["body"], "state": row["state"],
            "state_reason": row["state_reason"], "labels": [{"name": name} for name in row["labels"]],
            "created_at": stamp(row["created_at"]), "updated_at": stamp(row["updated_at"]),
            "closed_at": stamp(row["closed_at"]), "comments": count, "html_url": LINK % row["number"],
            "user": {"login": row["author"]}}


def comment_api(row):
    return {"id": row["id"], "body": row["body"], "created_at": stamp(row["created_at"]),
            "updated_at": stamp(row["updated_at"]), "user": {"login": row["author"]},
            "html_url": LINK % row["ticket"]}


def change(number, values):
    done = rest("PATCH", "tickets?number=eq.%d" % int(number), values, "return=representation")
    if not done:
        raise TicketError("HTTP 404: no ticket #%d" % int(number))
    return done[0]


CORRECTION, SETTLE_HOURS = "Owner correction:", 24
CAME_BACK = "Came back:"
# What the Daily Read has ruled on. Only a message in it counts as use, so a chat nobody read proves nothing.
RULED = os.environ.get("CORRECTIONS_STATE") or os.path.expanduser("~/owner-corrections/corrections.jsonl")
# A fix is proved over as many of the owner's messages as it used to take him to say the thing three times. Hearing it
# zero times in that many is then no accident. The cap keeps a thing he said once from waiting for months.
TIMES_OVER, MOST_MESSAGES = 3, 500


class TooLittleUse(TicketError):
    """The fix has not been said again, but too little was said since to show that it holds."""


def used(number, since):
    """(the owner's messages ruled on since a fix, how many its proof needs)."""
    try:
        with open(RULED, encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle if line.strip()]
    except (OSError, ValueError) as error:
        raise TicketError("#%s: what the owner said since the fix could not be read: %s" % (number, error)) from None
    start = datetime.datetime.fromisoformat(since.replace("Z", "+00:00"))
    before, after = [], []
    for row in rows:
        said = datetime.datetime.fromisoformat(row["at"].replace("Z", "+00:00"))
        (after if said > start else before).append(row)
    if any(row.get("ticket") == int(number) for row in after):
        raise TicketError("#%s: the owner said it again after its last fix, by the Daily Read's own ruling. Build a "
                          "stronger kind of fix and wait again" % number)
    times = sum(row.get("ticket") == int(number) for row in before)
    return len(after), min(MOST_MESSAGES, -(-TIMES_OVER * len(before) // times)) if times else MOST_MESSAGES


def settled(number):
    """An owner correction closes on real use with no repeat, never on the fix's own replay or on time alone."""
    held = comments([int(number)])[int(number)]
    waits = [c for c in held if c["body"].lstrip().startswith("Waits for its proof:")]
    if not waits:
        raise TicketError("#%s is an owner correction: it closes only after its fix has had %d hours of real use. "
                          "Conclude it `Waits for its proof:` with `unresolved` on, and close it on a re-check "
                          "%d hours later" % (number, SETTLE_HOURS, SETTLE_HOURS))
    since = waits[-1]["created_at"]
    if any(c["created_at"] > since and c["body"].lstrip().startswith(CAME_BACK) for c in held):
        raise TicketError("#%s: the owner said it again after its last fix (a `Came back:` comment follows the newest "
                          "`Waits for its proof:`). Build a stronger kind of fix and wait again" % number)
    age = time.time() - datetime.datetime.fromisoformat(since.replace("Z", "+00:00")).timestamp()
    if age < SETTLE_HOURS * 3600:
        raise TicketError("#%s: its newest `Waits for its proof:` is %.1f hours old; it closes once %d hours of use "
                          "pass with no `Came back:`" % (number, age / 3600, SETTLE_HOURS))
    read, needed = used(number, since)
    if read < needed:
        raise TooLittleUse("#%s: %d of the owner's messages have been read since its last fix, and its proof takes %d "
                           "with no repeat" % (number, read, needed))


def proved(number):
    """A wrong result's ticket closes on the look that opened it, never on a worker's word that it is fixed."""
    title = one(number)["title"]
    if title.startswith(CORRECTION):
        settled(number)
    asked = re.search(r"\(job:result-([\w.-]+)\)", title)
    if not asked:
        return
    try:
        seen = subprocess.run(["python3", os.path.expanduser("~/job-watch/job_watch.py"), "look", asked.group(1)],
                              capture_output=True, text=True, timeout=180)
        right, said = seen.returncode == 0, (seen.stdout or seen.stderr).strip()[-600:]
    except (OSError, subprocess.TimeoutExpired) as error:
        right, said = False, str(error)
    if not right:
        raise TicketError("#%s stays open until its look passes. The look says: %s. Conclude it `Waits for its proof:` "
                          "with `unresolved` on, and Job Watch closes it on the first look that passes" % (number, said))


def close(number, values):
    """Closes a ticket, and opens it again when the owner's word came in after proved() looked."""
    row = change(number, values)
    if row["title"].startswith(CORRECTION):
        try:
            settled(number)
        except TicketError:
            change(number, {"state": "open"})
            raise
    return row


def relabel(number, add=(), drop=()):
    done = rest("POST", "rpc/ticket_label", {"ticket": int(number), "add_labels": list(add),
                                              "drop_labels": list(drop)})
    if not done:
        raise TicketError("HTTP 404: no ticket #%d" % int(number))
    return done[0]


def create(title, body, labels):
    if not (title or "").strip():
        raise TicketError("a ticket needs a title")
    return rest("POST", "tickets", {"title": title.strip(), "body": body or "", "labels": sorted(set(labels))},
                "return=representation")[0]


def note(number, body):
    refused = undated(body)
    if refused:
        raise TicketError(refused)
    one(number)
    said = rest("POST", "ticket_comments", {"ticket": int(number), "body": body}, "return=representation")[0]
    # Read after the comment is in, so a close that checked before it landed is undone here.
    if body.lstrip().startswith(CAME_BACK) and one(number)["state"] == "closed":
        change(number, {"state": "open"})
        relabel(number, add=["tooling"], drop=["resolved", "unresolved"])
    return said


def request(method, path, payload=None):
    """Answers the issue paths of GitHub's REST API from the table."""
    where, _, query = path.lstrip("/").partition("?")
    asked, payload = dict(parse_qsl(query)), payload or {}
    match = re.fullmatch(r"repos/[^/]+/[^/]+/issues(?:/(\d+|comments/\d+)(?:/(comments|labels)(?:/(.+))?)?)?", where)
    if not match:
        raise TicketError("not a ticket path: %s" % where)
    number, part, label = match.groups()
    if number and number.startswith("comments/"):
        ident = int(number.split("/")[1])
        if method == "PATCH":
            done = rest("PATCH", "ticket_comments?id=eq.%d" % ident, {"body": payload["body"]}, "return=representation")
        else:
            done = rest("GET", "ticket_comments?id=eq.%d" % ident)
        if not done:
            raise TicketError("HTTP 404: no comment %d" % ident)
        return comment_api(done[0])
    size = min(int(asked.get("per_page", 30)), 100)
    skip = (int(asked.get("page", 1)) - 1) * size
    if number is None:
        if method == "POST":
            names = [name["name"] if isinstance(name, dict) else name for name in payload.get("labels") or []]
            return as_api(create(payload.get("title"), payload.get("body"), names))
        filters = []
        if asked.get("state", "open") != "all":
            filters.append(("state", "eq." + asked.get("state", "open")))
        if asked.get("labels"):
            filters.append(("labels", "cs." + quoted(asked["labels"].split(","))))
        if asked.get("since"):
            filters.append(("updated_at", "gte." + asked["since"]))
        order = "%s_at.%s" % (asked.get("sort", "created"), asked.get("direction", "desc"))
        query = filters + [("order", order + ",number.desc"), ("limit", size), ("offset", skip)]
        found = rest("GET", "tickets?" + urlencode(query))
        said = comments([row["number"] for row in found]) if found else {}
        return [as_api(row, len(said[row["number"]])) for row in found]
    if part == "comments":
        if method == "POST":
            return comment_api(note(number, payload["body"]))
        return [comment_api(row) for row in comments([int(number)])[int(number)][skip:skip + size]]
    if part == "labels":
        if method == "POST":
            done = relabel(number, add=payload.get("labels") or [])
        elif method == "DELETE" and label:
            done = relabel(number, drop=[unquote(label)])
        else:
            done = one(number)
        return [{"name": name} for name in done["labels"]]
    if method == "PATCH":
        save = change
        if payload.get("state") == "closed":
            proved(number)
            save = close
        row = save(number, {key: payload[key] for key in ("title", "body", "state", "state_reason", "labels")
                            if key in payload})
    else:
        row = one(number)
    return as_api(row, len(comments([int(number)])[int(number)]))


def filtered(value, jq):
    if not jq:
        print(json.dumps(value))
        return
    done = subprocess.run(["jq", "-rc", jq], input=json.dumps(value), text=True, capture_output=True)
    if done.returncode:
        raise TicketError("jq: %s" % done.stderr.strip()[:300])
    sys.stdout.write(done.stdout)


def body_of(args):
    if args.body_file is not None:
        if args.body_file == "-":
            return sys.stdin.read()
        with open(args.body_file) as handle:
            return handle.read()
    return args.body


def parsed(argv):
    """The arguments, with what each ticket verb needs and nothing `gh issue` would not take."""
    top = argparse.ArgumentParser(prog="tickets", allow_abbrev=False)
    kinds = top.add_subparsers(dest="kind", required=True)
    issue = kinds.add_parser("issue").add_subparsers(dest="verb", required=True)

    def verb(name, *flags, number=True):
        cmd = issue.add_parser(name, allow_abbrev=False)
        cmd.add_argument("--repo", "-R")
        if number:
            cmd.add_argument("number", type=lambda text: int(text.lstrip("#").rsplit("/", 1)[-1]))
        for names, options in flags:
            cmd.add_argument(*names, **options)

    many = {"action": "append", "default": []}
    body = [(("--body", "-b"), {}), (("--body-file", "-F"), {})]
    out = [(("--json",), {}), (("--jq", "-q"), {})]
    verb("list", (("--state", "-s"), {"default": "open", "choices": ["open", "closed", "all"]}),
         (("--label", "-l"), many), (("--search", "-S"), {}), (("--limit", "-L"), {"type": int, "default": 30}),
         *out, number=False)
    verb("view", (("--comments", "-c"), {"action": "store_true"}), *out)
    verb("create", (("--title", "-t"), {"required": True}), (("--label", "-l"), many), *body, number=False)
    verb("edit", (("--title", "-t"), {}), (("--add-label",), many), (("--remove-label",), many), *body)
    verb("comment", *body)
    verb("close", (("--comment", "-c"), {}),
         (("--reason", "-r"), {"default": "completed", "choices": ["completed", "not planned", "duplicate"]}))
    verb("reopen", (("--comment", "-c"), {}))
    api = kinds.add_parser("api", allow_abbrev=False)
    api.add_argument("path")
    api.add_argument("--method", "-X")
    api.add_argument("--header", "-H", **many)
    api.add_argument("--input")
    api.add_argument("--jq", "-q")
    return top.parse_args(argv)


def split(labels):
    return [name.strip() for value in labels for name in value.split(",") if name.strip()]


def listed(args):
    filters = [] if args.state == "all" else [("state", "eq." + args.state)]
    if args.label:
        filters.append(("labels", "cs." + quoted(split(args.label))))
    found = rows(filters + searched(args.search), args.limit)
    if not args.json:
        for row in found:
            print("%d\t%s\t%s\t%s\t%s" % (row["number"], row["state"].upper(), row["title"],
                                          ", ".join(row["labels"]), stamp(row["updated_at"])))
        return
    fields = args.json.split(",")
    said = comments([row["number"] for row in found]) if "comments" in fields and found else {}
    filtered([shaped(row, fields, said) for row in found], args.jq)


def viewed(args):
    row = one(args.number)
    said = comments([args.number])
    if args.json:
        filtered(shaped(row, args.json.split(","), said), args.jq)
        return
    print("title:\t%s\nstate:\t%s\nlabels:\t%s\nopened:\t%s\nnumber:\t%d\n--\n%s"
          % (row["title"], row["state"].upper(), ", ".join(row["labels"]), stamp(row["created_at"]),
             row["number"], row["body"]))
    for comment in said[args.number]:
        print("--\ncomment:\t%s\n%s" % (stamp(comment["created_at"]), comment["body"]))


def acted(args):
    if args.verb == "create":
        print(LINK % create(args.title, body_of(args), split(args.label))["number"])
        return
    if args.verb == "comment":
        text = body_of(args)
        if not (text or "").strip():
            raise TicketError("a comment needs a body")
        note(args.number, text)
    elif args.verb == "edit":
        values = {key: value for key, value in (("title", args.title), ("body", body_of(args))) if value is not None}
        if values:
            change(args.number, values)
        if args.add_label or args.remove_label:
            relabel(args.number, split(args.add_label), split(args.remove_label))
    else:
        if args.verb == "close":
            proved(args.number)
        if args.comment:
            note(args.number, args.comment)
        if args.verb == "close":
            close(args.number, {"state": "closed", "state_reason": args.reason.replace(" ", "_")})
        else:
            change(args.number, {"state": "open"})
    print(LINK % args.number)


def main(argv):
    args = parsed(argv)
    if args.kind == "api":
        payload = None
        if args.input:
            payload = json.load(sys.stdin if args.input == "-" else open(args.input))
        filtered(request(args.method or ("POST" if payload is not None else "GET"), args.path, payload), args.jq)
    else:
        {"list": listed, "view": viewed}.get(args.verb, acted)(args)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except TicketError as error:
        sys.exit("tickets %s: %s" % (shlex.join(sys.argv[1:4]), error))
