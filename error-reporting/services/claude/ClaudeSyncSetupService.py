"""The setup pass: compares each machine's skills, hooks, output styles, CLAUDE.md and settings with the
Mac mini's, and copies what differs."""

import base64
import hashlib
import os
import re
import time

import skill_list

from ClaudeProbeFolderService import stand_in
from ClaudeProbeSetupWriteService import CHANGED
from ClaudeSyncEditService import LESSONS, lift_lessons, prune_agreed, record_synced, superseded, written_here
from ClaudeSyncMainService import fetch_main, install_now, installed_differs, skip_change_seen
from ClaudeSyncRemoteService import Offline, remote
from ClaudeSyncSkillListService import own_skills, with_skills, write_mini_skills
from ClaudeSyncSkillsCopyService import copy_skills, match_engine, match_main
from ClaudeSyncSkipService import (
    SKIP_CAP, SKIP_PATH, SPENT_HOURS, for_machine, matches, read_skiplist, removal, spent_removes,
    unlisted_sections)
from ClaudeSyncSourceService import (
    NEVER_COPIED, NOTES_HEADING, NOTES_REL, QUIET_SECONDS, SECTION, SOURCE_DIR, refresh_source, source_file,
    with_notes)
from ClaudeSyncStateService import SETUP_SIDES, SIDES, load

LIST_LINES = 40
# The Finish Loop hook's settings lines. Raised when missing anywhere: a line lost on the Mac mini would
# otherwise be copied out as the truth.
REQUIRED_HOOKS = ("hook:Stop::FinishLoopService.py", "hook:SessionStart::FinishLoopService.py",
                  "hook:PreToolUse:mcp__ccd_turn__wrap_up:FinishLoopService.py",
                  "hook:MessageDisplay::FinishLoopService.py", "hook:UserPromptSubmit::FinishLoopService.py")


def units(listing, shared):
    """Everything compared on one machine, as name -> fingerprint. CLAUDE.md is compared
    by section, never as a whole file, and only the shared sections."""
    out = {rel: info["sha"] for rel, info in (listing.get("files") or {}).items()
           if rel not in NEVER_COPIED}
    out.update((SECTION + heading, info["sha"]) for heading, info in (listing.get("sections") or {}).items()
               if heading in shared)
    # A hook is its name (event, matcher, script), so it is missing or extra, never different.
    out.update((entry["name"], entry["name"]) for entry in listing.get("hooks") or [])
    return out


def setup_diff(source, target, patterns, shared):
    """(missing, different, extra) names between the Mac mini's list and one machine's.
    A CLAUDE.md section only the machine has is its own and never an extra."""
    mac = {k: v for k, v in units(source, shared).items() if not matches(k, patterns)}
    here = {k: v for k, v in units(target, shared).items() if not matches(k, patterns)}
    missing = sorted(set(mac) - set(here))
    different = sorted(k for k in set(mac) & set(here) if mac[k] != here[k])
    extra = sorted(k for k in set(here) - set(mac) if not k.startswith(SECTION))
    return missing, different, extra


def hook_key(name):
    """(event, script) of a hook's name hook:<event>:<matcher>:<script>, the part a matcher change leaves alone."""
    body = name[len("hook:"):]
    return body.split(":", 1)[0], body.rsplit(":", 1)[-1]


def setup_payload(source, target, diff, removable, synced, replace=frozenset()):
    """What one machine needs written to match the Mac mini: (payload, names waiting on a Mac mini mid-edit, [name, why]
    for what can't be copied, names edited there and kept). Names in replace are copied, never kept."""
    missing, different, extra = diff
    todo = set(missing) | set(different)
    files = source.get("files") or {}
    mtimes = source.get("mtimes") or {}
    payload = {"files": {}, "sections": {}, "sections_was": {}, "hooks_add": [], "remove_files": [],
               "remove_hooks": [], "archive": time.strftime("%Y%m%d")}
    waiting, refused, kept = [], [], []

    def fresh(changed):
        return changed is not None and source["at"] - changed < QUIET_SECONDS

    for rel in sorted(todo & set(files)):
        if written_here(rel, target, synced) and rel not in replace:
            kept.append(rel)
            continue
        if fresh(files[rel]["mtime"]):
            waiting.append(rel)
            continue
        try:
            with open(source_file(rel), "rb") as handle:
                data = handle.read()
        except OSError:
            refused.append([rel, "the Pi has no copy of it"])
            continue
        # The Pi's copy can move on after the Mac mini was listed (a change landing there mid-run, another run
        # refreshing the copy). Sending those bytes would leave the machine matching neither the list nor the
        # check after it, so only the bytes the list names go out; anything newer goes next run.
        if hashlib.sha256(data).hexdigest() != files[rel]["sha"]:
            waiting.append(rel)
            continue
        payload["files"][rel] = {"b64": base64.b64encode(data).decode(), "mode": files[rel]["mode"],
                                 "was": ((target.get("files") or {}).get(rel) or {}).get("sha")}
    for heading, info in (source.get("sections") or {}).items():
        if SECTION + heading in todo:
            if written_here(SECTION + heading, target, synced):
                kept.append(SECTION + heading)
            elif fresh(mtimes.get("CLAUDE.md")):
                waiting.append(SECTION + heading)
            else:
                payload["sections"][heading] = info["text"]
                payload["sections_was"][heading] = ((target.get("sections") or {}).get(heading) or {}).get("sha")
    have = set(target.get("files") or {}) | set(payload["files"])
    for entry in source.get("hooks") or []:
        name, rel = entry["name"], entry.get("rel")
        if name not in todo:
            continue
        if fresh(mtimes.get("settings.json")) or rel in waiting:
            waiting.append(name)
        elif not rel:
            refused.append([name, "its script isn't under ~/.claude, so it can't be copied"])
        elif rel not in have:
            refused.append([name, "its script %s isn't on that machine and isn't being copied" % rel])
        else:
            payload["hooks_add"].append(entry)
    # A hook's name holds its matcher, so a matcher changed on the Mac mini arrives as a new entry. The machine's
    # entry for the same event and script under another matcher is the old one, and goes as the new one comes.
    current = {hook_key(entry["name"]) for entry in source.get("hooks") or []}
    for name in extra:
        # A note that never matched the Mac mini was written on this machine, not deleted from the Mac mini.
        if name.startswith(NOTES_REL) and name not in synced and not removal(name, removable):
            kept.append(name)
        elif name.startswith("hook:") and hook_key(name) in current:
            payload["remove_hooks"].append(name)
        elif removal(name, removable) or (name.startswith(NOTES_REL) and source.get("has_notes")):
            payload["remove_hooks" if name.startswith("hook:") else "remove_files"].append(name)
    return payload, waiting, refused, kept


def renamed_hooks():
    """Old script name -> new, for each hook stand-in in the Pi's copy of the Mac mini's files whose date
    hasn't passed and whose file it stands for is there too."""
    out, today = {}, time.strftime("%Y-%m-%d")
    folder = source_file("hooks")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        found = stand_in(os.path.join(folder, name))
        if found and found[0] >= today and os.path.isfile(source_file(found[1])):
            out[name] = os.path.basename(found[1])
    return out


def lost_hooks(listing, label):
    """One attention line when a machine's settings no longer hold every REQUIRED_HOOKS line. Reads
    hook_names, every hook in its settings.json, not the compared list, which skip lines have thinned."""
    have = set(listing.get("hook_names") or [entry["name"] for entry in listing.get("hooks") or []])
    # A hook still on a file the Mac mini renamed runs the same code until the sync copies the stand-in
    # and the folder pass moves the hook, so it holds the line under its new name.
    renamed = renamed_hooks()
    have |= {name.rsplit(":", 1)[0] + ":" + renamed[name.rsplit(":", 1)[1]] for name in have
             if name.rsplit(":", 1)[1] in renamed}
    lost = [name for name in REQUIRED_HOOKS if name not in have]
    if not lost:
        return []
    return ["the %s's settings.json has lost the Finish Loop hook line%s %s" % (
        label, "s" if len(lost) > 1 else "", ", ".join(name.split(":", 1)[1] for name in lost))]


def settings_drift(source, target, label):
    """One attention line naming each shared setting this machine holds differently from the Mac mini."""
    mini, here = source.get("shared_settings") or {}, target.get("shared_settings") or {}
    apart = sorted(key for key in mini if mini[key] != here.get(key))
    return ["settings.json on the %s differs from the Mac mini's in %s" % (label, ", ".join(apart))] if apart else []


def own_sections(text, shared):
    """A machine's own CLAUDE.md pieces in order: each line starting "# " opens one, and only the
    first piece with a shared heading is shared."""
    out, taken = [], set()
    for piece in re.split(r"(?m)^(?=# )", text):
        heading = piece.split("\n", 1)[0][2:].strip() if piece.startswith("# ") else None
        if heading in shared and heading not in taken:
            taken.add(heading)
            continue
        out.append(piece)
    return out


def age_text(seconds):
    hours, minutes = int(seconds // 3600), int(seconds % 3600 // 60)
    return "%dh %02dm" % (hours, minutes)


def setup_report(label, diff, removable):
    missing, different, extra = diff
    out = ["@setup %s missing=%d different=%d extra=%d" % (label, len(missing), len(different), len(extra))]
    rows = [("missing", n) for n in missing] + [("different", n) for n in different] + \
           [("extra", n + (" (on the removal list)" if removal(n, removable) or n.startswith(NOTES_REL) else ""))
            for n in extra]
    out += ["  %s %s" % row for row in rows[:LIST_LINES]]
    if len(rows) > LIST_LINES:
        out.append("  ... and %d more" % (len(rows) - LIST_LINES))
    return out


def setup_pass(machines, up, dry_run, state, held_by):
    """Compares each machine's skills, hooks, output styles, CLAUDE.md and settings with the Mac mini's. Returns
    (lines to print, attention); notes go out as @setup lines so the status line is unchanged."""
    # Raised in report mode too: only a landed change may change the skip list or this code.
    why = fetch_main()
    changed = [] if why else installed_differs()
    caught_up = []
    if changed:
        # routine-install.sh fetches only every few minutes, so a fresh merge leaves the Pi one landing behind.
        # Installing now tells that apart from a copy changed on the Pi.
        install_now()
        still = installed_differs()
        caught_up = [name for name in changed if name not in still]
        changed = still
    listing = read_skiplist(SKIP_PATH)
    if listing is None:
        # A missing list copies nothing, and says so, since every hourly run would otherwise end ok.
        return (["@setup note: no skip list at %s, so the setup wasn't compared" % SKIP_PATH],
                ["skip list missing on this machine"])
    mode, skip, remove, shared, skip_notes, unsure, own = listing
    shared = set(shared)
    refused = []
    if caught_up:
        # The running code may be the older copy, so the run that caught up only reports.
        skip_notes.append("%s %s one landing behind main and %s installed from main now, so this run only "
                          "reports" % (", ".join(caught_up), "was" if len(caught_up) == 1 else "were",
                                       "was" if len(caught_up) == 1 else "were"))
        mode = "report"
    if why:
        refused.append("claude-sync can't confirm its files are the copies on main (%s), so this run only reports" % why)
        mode = "report"
    elif "skip.txt" in changed:
        refused.append("skip list changed on the Pi: it isn't the copy on main, so this run only reports")
        mode = "report"
    if [name for name in changed if name != "skip.txt"]:
        refused.append("claude-sync's installed %s isn't the copy on main, so this run only reports" % ", ".join(
            name for name in changed if name != "skip.txt"))
        mode = "report"
    if not why:
        # A run held back because skip.txt changed on main puts that commit in held_by.
        mode = skip_change_seen(state, mode, skip_notes, refused, held_by)
    if unsure:
        # A skip list that may be cut off or incomplete never copies, and says so in the status
        # line in report mode too, so a broken list on main reaches a person.
        refused.append("the setup skip list can't be trusted (%s), so this run only reports" % "; ".join(unsure))
        mode = "report"
    out = ["@setup mode: %s" % ("report (dry run)" if dry_run and mode == "apply" else mode)]
    out += ["@setup note: " + note for note in skip_notes]
    if len(skip) > SKIP_CAP:
        over = "the setup skip list has %d lines, over its cap of %d, so the setup wasn't compared" % (
            len(skip), SKIP_CAP)
        # Only an apply run files a ticket; a report run leaves the status line as it was.
        return out + ["@setup note: " + over], refused + ([over] if mode == "apply" and not dry_run else [])
    apply_on = mode == "apply" and not dry_run
    try:
        if "mini" in up:
            source = refresh_source(machines["mini"]["ssh"], for_machine(skip, "mini"))
            out.append("@setup source: the Mac mini, listed now")
        else:
            source = load(os.path.join(SOURCE_DIR, "manifest.json"), None)
            if source is None:
                return out + ["@setup note: the Mac mini is asleep and the Pi has no copy of its setup yet"], refused
            out.append("@setup source: the Pi's last good copy of the Mac mini's list, %s old" % age_text(
                time.time() - source["at"]))
    except Exception as error:  # in report mode a fault here leaves the rest of the run as it was
        out.append("@setup note: the setup compare broke: %s" % error)
        return out, refused + (["the setup sync broke: %s" % error] if apply_on else [])
    attention = refused
    if "mini" in up:
        attention += lost_hooks(source, machines["mini"]["label"])
    try:
        if "mini" in up:
            lines, found = write_mini_skills(machines["mini"]["ssh"], source, shared, apply_on)
            out += lines
            attention += found
    except Exception as error:
        attention.append("the My Skills list broke on the Mac mini: %s" % error)
    if "mini" in up:
        source, lines, found = public_skills(machines["mini"]["ssh"], source, for_machine(skip, "mini"), state, apply_on)
        out += lines
        attention += found
    headings = {"mini": [h for h in source.get("sections") or {}]}
    source = with_notes(source)
    shared |= {NOTES_HEADING, skill_list.HEADING}
    records = state.setdefault("setup", {}).setdefault("synced", {})
    for side in [side for side in records if side not in SETUP_SIDES]:
        del records[side]
    extras = {}
    for side in SETUP_SIDES:
        label = machines[side]["label"]
        if side in SIDES and side not in up:
            out.append("@setup note: the %s is off or asleep, so its setup wasn't compared" % label)
            continue
        # Each machine on its own: one that breaks doesn't stop the next one.
        try:
            synced = state.setdefault("setup", {}).setdefault("synced", {}).setdefault(side, {})
            lines, found = setup_machine(machines[side]["ssh"], label, source, for_machine(skip, side),
                                         for_machine(remove, side), shared, apply_on, synced, extras, side,
                                         headings, "mini" in up, machines["mini"]["ssh"])
            out += lines
            attention += found
        except Offline as error:  # a machine outside SIDES is not probed first, so it is found off here
            out.append("@setup note: the %s is off or asleep (%s), so its setup wasn't compared" % (label, error))
        except Exception as error:
            out.append("@setup note: the %s's setup compare broke: %s" % (label, error))
            attention += ["the setup sync broke on the %s: %s" % (label, error)] if apply_on else []
    attention += unlisted_sections(headings, shared, own, {side: machines[side]["label"] for side in headings})
    prune_agreed(state)
    spent = spent_removes(remove, extras, state, time.time())
    out += ["@setup spent remove line: " + line for line in spent]
    if spent:
        attention.append("skip.txt has %d remove line%s with nothing left to remove on any machine for %d hours, "
                         "so cut %s from the list: %s" % (len(spent), "s" if len(spent) > 1 else "", SPENT_HOURS,
                                                          "them" if len(spent) > 1 else "it", ", ".join(spent)))
    return out, attention


def public_skills(host, source, skip, state, apply_on):
    """Brings the Mac mini's /systems and /system in step with Systemizer and its other skills up to any newer version on
    main, then .skills on main in step with the Mac mini.
    Returns (the Mac mini's list as it is after that, lines to print, attention)."""
    out, attention = [], []
    try:
        written = match_engine(host, source) if apply_on else []
        if written:
            source = refresh_source(host, skip)
            out.append("@setup Mac mini: wrote %s as Systemizer has them" % ", ".join(written))
    except Exception as error:
        attention.append("the Mac mini's /systems skill could not be matched to Systemizer: %s" % error)
    try:
        written = match_main(host, source) if apply_on else []
        if written:
            source = refresh_source(host, skip)
            out.append("@setup Mac mini: wrote %s as main has them" % ", ".join(written))
        lines, found = copy_skills(source, state, apply_on)
        out += lines
        attention += found
    except Exception as error:
        attention.append("the public skills copy did not go through: %s" % error)
    return source, out, attention


def setup_machine(host, label, source, patterns, removable, shared, apply_on, synced, extras, side, headings,
                  live=True, mini_host=None):
    """Compares one machine with the Mac mini and, with apply_on, copies to it. Returns (lines, attention) and fills
    extras[side] and headings[side]. live is whether source was listed off the Mac mini this run."""
    out, attention = [], []
    target = remote(host, "setup-list", payload={"skip": patterns})
    headings[side] = [h for h in target.get("sections") or {} if h != NOTES_HEADING]
    source = with_skills(source, patterns, own_skills(host, source, target))[0]
    diff = setup_diff(source, target, patterns, shared)
    out += setup_report(label, diff, removable)
    if not apply_on:
        record_synced(synced, source, target)
        extras[side] = set(diff[2])
        return out, attention + lost_hooks(target, label)
    payload, waiting, refused, kept = setup_payload(source, target, diff, removable, synced,
                                                    superseded(host, source, target, diff, synced))
    # A lesson a run wrote on this machine while the Mac mini's copy stood still goes to the Mac mini, and from
    # there to every machine; only a lessons file changed on both sides is kept and raised below.
    lifted = lift_lessons(host, mini_host, source, kept, synced) if live and mini_host else []
    kept = [rel for rel in kept if rel not in lifted]
    # An edit made here is kept and raised every run until a person settles it. An asleep Mac mini's last listing can't
    # tell one from a change the Mac mini already sent out, so then it is only printed.
    # One written there in the last QUIET_SECONDS is most often a change on its way to every machine, caught between
    # two of them; it is kept and printed, and raised next run if the Mac mini has not caught up by then.
    machine_files, claude_md = target.get("files") or {}, (target.get("mtimes") or {}).get("CLAUDE.md")
    now = target.get("at") or time.time()

    def recent(rel):
        changed = claude_md if rel.startswith(SECTION) else (machine_files.get(rel) or {}).get("mtime")
        return changed is not None and now - changed < QUIET_SECONDS

    found = ["%s on %s since it last matched the Mac mini, kept: %s" % (
        "lesson written" if rel.endswith(LESSONS) else "edited", label, rel) for rel in kept if not recent(rel)]
    out += ["  edited on %s in the last %d min, kept; raised if it still differs next run: %s" % (
        label, QUIET_SECONDS // 60, rel) for rel in kept if recent(rel)]
    if live:
        attention += found
    else:
        out += ["  %s; raised when the Mac mini answers" % line for line in found]
    payload["shared"] = sorted(shared)
    done = remote(host, "setup-apply", payload=payload, timeout=600)
    out.append("@setup %s: copied %d files, wrote %d CLAUDE.md sections, added %d hooks, "
               "archived %d files and removed %d hooks" % (
                   label, len(done["copied"]), len(done["sections"]), len(done["hooks_added"]),
                   len(done["removed"]), len(done["hooks_removed"])))
    out += ["  waits (the Mac mini changed it in the last %d min) %s" % (QUIET_SECONDS // 60, n) for n in waiting]
    out += ["  lesson written on the %s copied to the Mac mini: %s" % (label, n) for n in lifted]
    out += ["  not copied %s: %s" % (n, why) for n, why in refused + done["refused"]]
    attention += ["the setup sync stopped a write on the %s: %s" % (label, why) for why in done["guard"]]
    fresh = remote(host, "setup-list", payload={"skip": patterns})
    # Checked from a fresh read with this file's own parser, not the copy step's.
    if own_sections(fresh.get("claude_md") or "", shared) != own_sections(target.get("claude_md") or "", shared):
        attention.append("the setup sync changed the %s's own CLAUDE.md sections" % label)
    if fresh.get("settings_rest") != target.get("settings_rest"):
        attention.append("the setup sync changed the %s's settings.json outside its hooks block" % label)
    attention += lost_hooks(fresh, label) + settings_drift(source, fresh, label)
    after = setup_diff(source, fresh, patterns, shared)
    out += setup_report(label + " after apply", after, removable)
    record_synced(synced, source, fresh)
    extras[side] = set(after[2])
    headings[side] = [h for h in fresh.get("sections") or {} if h != NOTES_HEADING]
    # A copy that didn't take files a ticket. What waits on a Mac mini mid-edit goes next run, and
    # a kept edit has its own line above; a name edited there since it was listed goes next run too.
    later = waiting + kept + [n for n, why in done["refused"] if why == CHANGED]
    left = [n for n in after[0] + after[1] if n not in later]
    if left:
        attention.append("setup differs on %s: %s%s" % (
            label, left[0], " and %d more" % (len(left) - 1) if len(left) > 1 else ""))
    return out, attention
