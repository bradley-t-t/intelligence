"""What counts as a wrong result. Each rule takes the facts one look read and returns what is wrong, in words.

A rule reads facts only, never a system's own word that it worked, and touches nothing outside itself, so the landing
check can hand it the planted failure in results.json and refuse a rule that passes it."""

# The Claude app is what remote work runs through, so its window belongs on the screen.
KEEP_ON_SCREEN = {"Claude"}
SCREEN_IDLE = 5400      # seconds with nobody at the keyboard, longer than the cleaner's own hour
SCREEN_WORK = 14400     # seconds a window opened by remote work may stay up while busy
SCREEN_BUSY = 3.0       # percent of one core above which an app somebody opened is in use


def screen(facts):
    if facts["locked"]:
        return ["the screen is locked, so nothing can see or clear a prompt on it"]
    if facts["idle"] < SCREEN_IDLE:
        return []
    wrong = ["a prompt from %s is waiting on the screen" % name for name in sorted(set(facts["prompts"]))]
    for window in facts["windows"]:
        left = window["age"] > SCREEN_WORK if window["work"] else window["cpu"] < SCREEN_BUSY
        if window["app"] not in KEEP_ON_SCREEN and left:
            wrong.append("%s is still on the screen, %d hours after it was opened"
                         % (window["app"], window["age"] // 3600))
    return sorted(set(wrong))


def alike(facts):
    """Facts are {part: {machine: fingerprint}}: every machine that answered should hold the same one."""
    wrong = []
    for part, held in sorted(facts.items()):
        if len(set(held.values())) > 1:
            groups = {}
            for machine, mark in sorted(held.items()):
                groups.setdefault(mark, []).append(machine)
            wrong.append("%s: %s" % (part, " differs from ".join(" and ".join(g) for g in groups.values())))
    return wrong


def at_most(facts):
    """Facts are {what is measured: [measured, the most it may be]}."""
    return ["%s: %s, over the limit of %s" % (what, got, most)
            for what, (got, most) in sorted(facts.items()) if got > most]


def at_least(facts):
    """Facts are {what is measured: [measured, the least it may be]}."""
    return ["%s: %s, under the least allowed of %s" % (what, got, least)
            for what, (got, least) in sorted(facts.items()) if got < least]


def none_left(facts):
    """Facts are a list naming each thing that should not be there."""
    return ["%s" % one for one in facts[:10]] + (["and %d more" % (len(facts) - 10)] if len(facts) > 10 else [])


def reading(facts):
    """Facts are the reviewer's own verdict on a result no script can judge."""
    return [] if facts["verdict"] == "pass" else [facts["saw"]]


RULES = {rule.__name__: rule for rule in (screen, alike, at_most, at_least, none_left, reading)}


def systems(results):
    """The systems the list covers. A line whose `system` names another one looks at a part of it, so one system can hold
    several lines, each with a look and a ticket of its own."""
    return {one.get("system") or slug for slug, one in results.items()}


def faults(results, slugs):
    """What stops the list from covering every system: one without a line, a line for no system, and a line whose
    rule lets its own planted failure through."""
    covered = systems(results)
    lines = ["%s has no line in results.json, so nothing outside it looks at its result" % slug
             for slug in sorted(set(slugs) - covered)]
    lines += ["%s is in results.json and is no system" % slug for slug in sorted(covered - set(slugs))]
    for slug, one in sorted(results.items()):
        if len((one.get("shows") or "").split()) < 6:
            lines.append("%s does not say what a person would see when it worked" % slug)
        if one.get("read"):
            if len(one["read"].split()) < 6 or one.get("look"):
                lines.append("%s has to say where the reviewer looks, and have no script look beside it" % slug)
        elif one.get("rule") not in RULES or not one.get("look"):
            lines.append("%s names no look and rule, and no place for the reviewer to read" % slug)
        else:
            try:
                caught = RULES[one["rule"]](one["planted"])
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                caught, lines = True, lines + ["%s cannot judge its planted failure: %r" % (slug, error)]
            if not caught:
                lines.append("%s passes its own planted failure" % slug)
    return lines
