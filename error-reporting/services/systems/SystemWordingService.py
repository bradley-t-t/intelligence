"""The wording rules of SYSTEMS.md, as the faults they find in a system's entry."""
import collections
import re

import SystemColorService as colors
import SystemNetworkService as network
from SystemEntryService import newest_prior

# A system's name is only what it is: no brackets and no slash command such as /ship.
NAME_NOISE = re.compile(r"[()\[\]{}]|(^|\s)/\w")

SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "off", "on", "or", "the", "to", "with"}


def title_cased(words):
    parts = words.split()
    return all(not part[0].isalpha() or part[0].isupper() or (index and part in SMALL_WORDS)
               for index, part in enumerate(parts))


# An arrow says what the box it leaves does, in the present tense: "Counts", "Opens a ticket", "Is read".
# The arrow of a missing loop says what does not happen: "Not counted", "No ticket", "Never pruned".
MISSING_WORDS = ("Not", "No", "Never")

# One act has one label on every chart (SYSTEMS.md, Wording). The Failure Door is the box headed
# "Failure Door"; the many boxes that only link to `routine-failure-door` stand for something else
# in their own chart (a watchdog, a sign-in helper, a ticket list) and keep their own labels.
DOOR_HEADING = "Failure Door"
DOOR_LABEL = "Fails"
TICKET_LABEL = "Opens a ticket"
# A label that means opening a ticket: a verb for making one, and the ticket it makes.
OPENS_A_TICKET = re.compile(r"^(Opens|Files|Raises|Mints|Creates|Writes|Adds|Logs|Reports)\b.*\btickets?\b")


def arrow_fault(label, kind, into=None):
    """Why an arrow label breaks the one grammar every chart uses, or None. `into` is the box the
    arrow points at, whose heading decides the two labels that are fixed."""
    if not label:
        return "has no label"
    if not label[0].isupper() or any(mark in label for mark in ".?:;!"):
        return "is not a phrase that starts with a capital and has no stop, colon or question mark"
    first = label.split()[0]
    if kind == "miss":
        return None if first in MISSING_WORDS else 'does not say what does not happen, starting "Not", "No" or "Never"'
    if first in MISSING_WORDS or not (first.endswith("s") or first == "Are"):
        return "does not say what the box it leaves does, starting with a verb such as Counts or Is"
    if door(into) and label != DOOR_LABEL:
        return f'into the {DOOR_HEADING} does not say "{DOOR_LABEL}", the one label for that act'
    if OPENS_A_TICKET.match(label) and label != TICKET_LABEL:
        return f'says a ticket is opened in its own words, not "{TICKET_LABEL}", the one label for that act'
    return None


# What a gate does with a thing it says no to, the only three words its arrow may carry.
GATE_SAYS = ("Refuses", "Sends back", "Holds")


def gate_faults(drawing):
    """Every gate that does not stand on exactly one flow or says no in its own words, and every other loop drawn on a flow."""
    kinds = {n[0]: n[4] if len(n) > 4 else "part" for n in drawing["nodes"]}
    found, on = [], collections.Counter()
    for start, end, label in (e[:3] for e in drawing["edges"]):
        if ">" not in end:
            continue
        on[start] += 1
        if kinds[start] == "gate" and label not in GATE_SAYS:
            found.append(f'gate {start} says "{label}", not one of {", ".join(GATE_SAYS)}')
        elif kinds[start] not in ("gate", "miss"):
            found.append(f"box {start} points at a flow and is not a gate")
    return found + [f"gate {name} stands on {on[name]} flows, not one" for name, kind in kinds.items() if kind == "gate" and on[name] != 1]


def door(node):
    """Whether a box is the Routine Failure Door: the heading every chart gives it, and the link
    that says which system it is, where the chart carries one."""
    if not node:
        return False
    heading = str(node.get("label", "")).partition("\n")[0].strip()
    return heading == DOOR_HEADING or (
        "routine-failure-door" in (node.get("links") or []) and heading.endswith(DOOR_HEADING))


# The newest prior's why is the note the page shows at the top of a system as What Changed, read by the owner. It says what
# the system now does differently, in plain words, and never describes the chart itself.
NOTE_LIMIT = 200
NOTE_JARGON = re.compile(r"#\d|\b[0-9a-f]{7,40}\b|\bUTC\b|\w\.(py|json|md|sh|tsv|svg|yml|txt)\b|\bsunday#", re.I)
NOTE_CHART = re.compile(r"\bbox(es)?\b|\blabels?\b|\bnow says\b|\bno longer says\b|\bis drawn\b|\bredrawn\b", re.I)


def update_note_fault(why):
    """Why an update note is not a short plain-English note for the owner, or None."""
    if len(why) > NOTE_LIMIT:
        return f"is {len(why)} characters, over {NOTE_LIMIT}"
    if len(re.findall(r"[.!?](\s|$)", why)) > 2:
        return "is more than two sentences"
    if NOTE_JARGON.search(why):
        return "names a ticket, commit, file or UTC time"
    if NOTE_CHART.search(why):
        return "describes the chart instead of what the system does"
    if not re.search(r"\bbecause\b", why, re.I):
        return 'gives no reason: say what changed, "because" why, "so" what it means'
    if not re.search(r"\bso\b", why, re.I):
        return 'gives no outcome: say what changed, "because" why, "so" what it means'
    return None


# A box says what its part does in few words, and never how it has fared so far: a run's history goes stale and tells the
# owner nothing about how the system works. SYSTEMS.md, Wording, gives both rules.
BOX_LIMIT = 110
BOX_SENTENCES = 2
BOX_HISTORY = re.compile(r"(^|[.!?] )(It|That|This|They|None|Nothing|Its \w+|The drain|No \w+) (has|have) (not|never|been|\w+ed|caught|held|undone|taken|put|begun)\b|\byet\b|\bso far\b|\b20\d\d-\d\d", re.I)


def box_faults(text):
    """Why the words under a box's heading are more than a reader needs, one line each."""
    words = " ".join(text.split())
    found = [f"has {len(words)} characters under its heading, over {BOX_LIMIT}"] * (len(words) > BOX_LIMIT)
    found += [f"has more than {BOX_SENTENCES} sentences"] * (len(re.findall(r"[.!?](\s|$)", words)) > BOX_SENTENCES)
    found += ["says how it has fared so far instead of what it does"] * bool(BOX_HISTORY.search(words))
    return found


def wording_faults(system):
    """Every name, goal, box and arrow that breaks the wording rules in SYSTEMS.md, one line each."""
    slug, found = system["slug"], []
    if not title_cased(system["name"]):
        found.append(f'{slug} name "{system["name"]}" is not in Title Case')
    if NAME_NOISE.search(system["name"]):
        found.append(f'{slug} name "{system["name"]}" carries brackets or a command; a name says what the system is, and its files say how it is run')
    if not system.get("goal", "").endswith("."):
        found.append(f"{slug} goal does not end with a period")
    newest = newest_prior(system)
    if newest and update_note_fault(newest["why"]):
        found.append(f"{slug} update note {update_note_fault(newest['why'])}")
    for which, drawing in [("now", system["now"])] + [(p["until"], p) for p in system.get("prior", [])]:
        nodes, edges = network.parts(drawing)
        for node in nodes.values():
            heading, _, rest = node["label"].partition("\n")
            if not title_cased(heading):
                found.append(f'{slug} {which} box "{heading}" is not in Title Case')
            if rest and not rest.endswith("."):
                found.append(f'{slug} {which} box "{heading}" does not end its sentence with a period')
            # The page shows the chart now and the newest prior beside it, so both are held to the same length.
            if drawing is system["now"] or drawing is newest:
                found += [f'{slug} {which} box "{heading}" {fault}' for fault in box_faults(rest)]
        # A prior is the record of how a chart was; it meets the arrow grammar once it is copied from a `now` that does.
        # The arrows a gate makes on its flow are worded by the drawing, so its own arrow is read from the entry.
        if which == "now":
            found += [f"{slug} now {line}" for line in gate_faults(drawing)]
        for edge in [e for e in edges if not e.get("pipe") and not e.get("made")] if which == "now" else []:
            fault = arrow_fault(edge["label"], edge["kind"], nodes.get(edge["to"]))
            if fault:
                found.append(f'{slug} {which} arrow "{edge["label"]}" from {edge["from"]} to {edge["to"]} {fault}')
    return found


def undefined(system):
    """What keeps a reader from knowing what the system keeps track of, as one line each."""
    nodes, edges = network.parts(system["now"])
    stocks = {name for name, node in nodes.items() if node["kind"] == "stock"}
    found = [f'{system["slug"]} has no sentence that defines its stock'] * (not system.get("stock", "").endswith("."))
    found += [f'{system["slug"]} does not say whether to keep its stock {", ".join(colors.KEEP)}'] * (system.get("keep") not in colors.KEEP)
    found += [f'{system["slug"]} has {len(stocks)} stocks, not one'] * (len(stocks) != 1)
    for end, words in (("to", "adds to"), ("from", "takes from")):
        if not any(e["kind"] == "flow" and e[end] in stocks for e in edges):
            found.append(f'{system["slug"]} has nothing that {words} its stock')
    return found
