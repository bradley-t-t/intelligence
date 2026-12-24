"""Connectors, tool switches and plugins: the three-way merge between the Mac mini and the PC, what each
machine needs written, and the merged plugins on the machines outside the merge."""

import base64
import json
import os
import re

from ClaudeSyncRemoteService import Offline, remote
from ClaudeSyncStateService import SIDES, load

CATEGORIES = ("servers", "toggles", "plugins")
# The app reads these when it starts and can write its own copy back while it runs.
APP_MANAGED = ("servers", "toggles")
NAMES = {"servers": "connector", "toggles": "tool switch", "plugins": "plugin"}
# Connectors only a Mac mini has, beyond the extensions whose manifests say so.
MAC_ONLY = {"Claude Code iOS Simulator"}
# Connectors a person turns on in the app's settings. A difference is mentioned, never changed.
SWITCHES = {"computer-use": "Computer use"}


def items(category, picture):
    """One machine's share of a category as name -> value, so any two compare as plain dicts."""
    data = picture.get(category)
    if data is None:
        return None
    if category == "servers":
        return {name: json.dumps(spec, sort_keys=True) for name, spec in data.items()}
    if category == "plugins":
        return {name: "on" for name in data}
    return {"%s\t%s" % (owner, entry): "off" for owner, entries in data.items() for entry in entries}


def merge(base, mac, pc):
    """The three-way merge: whichever side moved away from base wins, and the Mac mini when both did."""
    final = {}
    for name in sorted(set(base) | set(mac) | set(pc)):
        was, m, p = base.get(name), mac.get(name), pc.get(name)
        if m == p or p == was:
            value = m
        elif m == was:
            value = p
        else:
            value = m
        if value is not None:
            final[name] = value
    return final


def portable(spec_json, to_os):
    """Whether a connector's definition can run on the other machine: it names no path of its own OS."""
    values = []

    def walk(node):
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, str):
            values.append(node)

    walk(json.loads(spec_json))
    for value in values:
        if to_os == "win32" and (value.startswith("/") or value.startswith("~")):
            return False
        if to_os != "win32" and (re.match(r"^[A-Za-z]:[\\/]", value) or "\\" in value or
                                 re.search(r"\.(exe|cmd|bat|ps1)$", value, re.I)):
            return False
    return True


def payload_for(category, current, final):
    """What one machine needs written to match final, in probe.py's apply format."""
    to_set = {n: v for n, v in final.items() if current.get(n) != v}
    to_remove = sorted(n for n in current if n not in final)
    if not to_set and not to_remove:
        return None
    if category == "servers":
        return {"set": {n: json.loads(v) for n, v in to_set.items()}, "remove": to_remove}
    if category == "plugins":
        return {"set": {n: True for n in to_set}, "remove": to_remove}
    owners = {}
    for key in set(final) | set(current):
        owners.setdefault(key.split("\t", 1)[0], [])
    for key in final:
        owner, entry = key.split("\t", 1)
        owners[owner].append(entry)
    touched = {key.split("\t", 1)[0] for key in list(to_set) + to_remove}
    return {"set": {owner: sorted(owners[owner]) for owner in sorted(touched)}}


def describe(category, names):
    shown = [n.split("\t", 1)[1] if category == "toggles" else n for n in sorted(names)]
    return ", ".join(shown)


def platform_only(pictures):
    """Connector names one machine's sessions can have that the other's never will."""
    out = set(MAC_ONLY) | set(SWITCHES)
    for side, other in (("mini", "pc"), ("pc", "mini")):
        other_os = pictures[other]["os"]
        for ext in pictures[side].get("extensions") or []:
            platforms = ext.get("platforms")
            if platforms and other_os not in platforms:
                out.add(ext["name"])
        out |= set((pictures[side].get("servers") or {}).keys())
    return out


def compare_connectors(pictures, labels):
    """What sessions get on each machine, from the app logs. Returns (attention, notes)."""
    attention, notes = [], []
    lists = {side: pictures[side].get("connectors") for side in SIDES}
    for side in SIDES:
        account = (lists[side] or {}).get("account") or {}
        # None after some means this machine's app lost the account's connectors, so its sessions
        # go without them; None with none ever seen is an account with none.
        if account.get("count") == 0 and account.get("most"):
            attention.append(
                "the %s's Claude app has handed its sessions none of your account's %d connectors since %s: "
                "sign in to Claude there again and reopen it" % (labels[side], account["most"], account["when"]))
    # Newer app builds log only how many connectors a session got, not their names, so the
    # names are compared only where both logs still list them.
    if not all(lists[side] and lists[side].get("names") is not None for side in SIDES):
        notes.append("no session connector names in one app's log, so only the account's connector counts were read")
        return attention, notes
    names = {side: set(lists[side]["names"]) for side in SIDES}
    for switch, label in SWITCHES.items():
        for side, other in (("mini", "pc"), ("pc", "mini")):
            if switch in names[side] and switch not in names[other]:
                notes.append("%s is switched off on the %s (a setting only you change)" % (label, labels[other]))
    skip = platform_only(pictures)
    for side, other in (("mini", "pc"), ("pc", "mini")):
        missing = names[side] - names[other] - skip
        if not missing:
            continue
        lead, lag = lists[side].get("at") or 0, lists[other].get("at") or 0
        what = "the %s's sessions don't get %s, which the %s's do" % (labels[other], ", ".join(sorted(missing)), labels[side])
        if lag >= lead:
            attention.append(what)
        else:
            notes.append(what + " (the %s hasn't opened a session since)" % labels[other])
    return attention, notes


def follower_plugins(host, label, have, final, source_picture, dry_run):
    """Gives a machine outside the merge the merged plugins. A plugin only that machine has is kept and
    said, like a file only one machine has, since work there may need it. Returns (lines, attention)."""
    lines, attention = [], []
    missing, extra = sorted(set(final) - have), sorted(have - set(final))
    if extra:
        lines.append("%s: keeps plugin %s, which the Mac mini and the PC don't have" % (label, ", ".join(extra)))
    if not missing:
        return lines, attention
    if dry_run:
        lines.append("would: %s: set plugin %s" % (label, ", ".join(missing)))
        return lines, attention
    wanted = {n.split("@", 1)[1] for n in missing if "@" in n}
    known = {k: v for k, v in (source_picture.get("marketplaces") or {}).items() if k in wanted}
    payload = {"plugins": {"set": {n: True for n in missing}, "remove": [], "marketplaces": known}}
    try:
        outcome = remote(host, "apply", base64.b64encode(json.dumps(payload).encode()).decode())
    except Exception as error:
        return lines, ["couldn't give the %s plugin %s: %s" % (label, ", ".join(missing), error)]
    if set(missing) <= set(outcome.get("plugins") or []):
        lines.append("%s: set plugin %s" % (label, ", ".join(missing)))
    else:
        attention.append("the %s still lacks plugin %s after it was written" % (label, ", ".join(missing)))
    return lines, attention


def all_followers(machines, final, source_picture, dry_run):
    """The merged plugins on the Pi, and on the MacBook when it is awake."""
    lines, attention = [], []
    settings = load(os.path.join(os.path.expanduser("~"), ".claude", "settings.json"), None)
    if isinstance(settings, dict):
        have = {n for n, on in (settings.get("enabledPlugins") or {}).items() if on is True}
        lines, attention = follower_plugins(None, "Pi", have, final, source_picture, dry_run)
    else:
        attention.append("couldn't read the Pi's settings.json, so its plugins aren't compared")
    host, label = machines["mac"]["ssh"], machines["mac"]["label"]
    try:
        have = items("plugins", remote(host, "probe"))
    except Offline:
        return lines, attention
    except Exception as error:
        return lines, attention + ["couldn't read the %s: %s" % (label, error)]
    if have is None:
        return lines, attention + ["couldn't read the %s's settings.json, so its plugins aren't compared" % label]
    more_lines, more_attention = follower_plugins(host, label, set(have), final, source_picture, dry_run)
    return lines + more_lines, attention + more_attention
