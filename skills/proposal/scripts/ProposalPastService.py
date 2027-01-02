"""How earlier sheets went, from the saved profiles."""

import collections
import datetime
import difflib
import json
import os
import re


def _parsed(v):
    """A JSON string decoded; anything else as it is."""
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def _names(v):
    """Add-on or service names from a list of name strings or {name} objects,
    a JSON string of either, or a " | " joined string; None when not recorded."""
    v = _parsed(v)
    if v is None:
        return None
    if isinstance(v, str):
        v = v.split(" | ")
    if isinstance(v, dict):
        v = [v]
    if not isinstance(v, list):
        raise ValueError(f"an add-on list is a {type(v).__name__}")
    out = [x.get("name") if isinstance(x, dict) else x for x in v]
    return [n.strip() for n in out if isinstance(n, str) and n.strip()]


def _rows(v):
    """The row list, bare or wrapped in an object by the SQL tool."""
    v = _parsed(v)
    if isinstance(v, dict):
        if "status" in v:
            return [v]
        for inner in v.values():
            inner = _parsed(inner)
            if isinstance(inner, (list, dict, str)):
                try:
                    return _rows(inner)
                except ValueError:
                    pass
        raise ValueError("no row list inside the answer")
    if isinstance(v, str):
        return _rows(_found(v))
    if not isinstance(v, list) or not all(isinstance(r, dict) for r in v):
        raise ValueError("the answer is not a list of rows")
    return v


def _found(text):
    """The first JSON list of rows in text, such as the SQL tool's answer with
    its note and <untrusted-data-...> tags around the list."""
    for t in (text, text.replace('\\"', '"')):
        for at in (m.start() for m in re.finditer(r"\[", t)):
            try:
                v, _ = json.JSONDecoder().raw_decode(t, at)
            except ValueError:
                continue
            if isinstance(v, list) and all(isinstance(r, dict) for r in v):
                return v
    raise ValueError("no list of rows anywhere in the answer")


def _same(a, b):
    key = lambda n: re.sub(r"[^a-z0-9]", "", n.lower())
    short, long_ = sorted((key(a), key(b)), key=len)
    words = lambda n: re.findall(r"[a-z0-9]+", n.lower())
    sw, lw = sorted((words(a), words(b)), key=len)
    abbreviated = len(short) >= 4 and len(sw) <= len(lw) and all(l.startswith(w) for w, l in zip(sw, lw))
    return (short == long_ or abbreviated or (len(short) >= 10 and long_.startswith(short))
            or difflib.SequenceMatcher(None, short, long_).ratio() >= 0.85)


def past(rows_path):
    """How earlier sheets went, from the rows the outcome select answered: counts,
    the services on paid sheets, and each add-on offered and paid. Names only,
    never a price. Never stops the proposal: anything unreadable is one line."""
    try:
        rows = _rows(open(os.path.expanduser(rows_path)).read())
        today = datetime.date.today().isoformat()
        paid = [r for r in rows if r.get("status") == "paid"]
        open_ = [r for r in rows if r.get("status") == "open"]
        expired = [r for r in open_ if str(r.get("good_until") or "9999")[:10] < today]
        sold = collections.Counter(n for r in paid for n in (_names(r.get("items")) or []))
        offered, taken, unrecorded = collections.Counter(), collections.Counter(), 0
        for r in rows:
            names = set(_names(r.get("addons")) or [])
            if r.get("status") == "paid":
                got = _names(r.get("paid_addons"))
                if got is None:
                    unrecorded += 1
                else:
                    taken.update(set(got))
                    names |= set(got)
            offered.update(names)
        never = sorted(n for n in offered if not taken[n])
        lines = [
            f"Past sheets: {len(paid)} paid, {len(open_) - len(expired)} open, {len(expired)} expired unpaid",
            "Services on paid sheets: " + (", ".join(f"{n} ({c})" for n, c in sold.most_common()) or "none"),
            "Add-ons: " + (", ".join(f"{n} (offered {offered[n]}, paid {taken[n]})"
                                     for n in sorted(offered, key=lambda n: (-taken[n], -offered[n], n))) or "none"),
            "Add-ons offered and never paid: " + (", ".join(never) or "none"),
        ]
        twins = [f"{a} / {b}" for a in never for b in taken if _same(a, b)]
        if twins:
            lines.append("Maybe one add-on under two names: " + ", ".join(twins))
        if unrecorded:
            lines.append(f"Paid sheets with no add-on record: {unrecorded}")
    except Exception as e:
        print(f"PAST PROPOSALS UNREADABLE, say so in the reply: {e}")
        return
    print("\n".join(lines))
