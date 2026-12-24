#!/usr/bin/env python3
"""Keeps the Mac mini's and PC's connectors, tool switches and plugins the same, checks hooks and logins,
keeps Claude Code and the Claude app current on all four machines, and sends the PC a test prompt. Args: --dry-run, show. The last printed line is the verdict."""

import base64
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from ClaudeSyncAppService import (
    APP_MANAGED, CATEGORIES, NAMES, all_followers, compare_connectors, describe, items, merge, payload_for,
    portable)
from ClaudeSyncRemoteService import Offline, prompt_test, remote
from ClaudeSyncSetupService import setup_pass
from ClaudeSyncStateService import SIDES, STATE_PATH, config, load, save_state
from ClaudeSyncVersionService import version_pass


def hook_problems(pictures, labels):
    """Hook repairs to apply per machine, and the problems no repair covers."""
    fixes, attention = {}, []
    for side, picture in pictures.items():
        for hook in picture.get("hooks") or []:
            repairs = hook.get("fixes") or {}
            for target in hook["missing"]:
                if target in repairs:
                    written, new = repairs[target]
                    fixes.setdefault(side, {})[written] = new
                elif target.startswith("program:"):
                    attention.append("the %s's %s hook needs %s, which isn't installed" % (
                        labels[side], hook["event"], target[8:]))
                else:
                    attention.append("the %s's %s hook runs %s, which isn't there" % (
                        labels[side], hook["event"], target))
            for broken in hook.get("broken") or []:
                attention.append("the %s's %s hook script doesn't parse: %s" % (labels[side], hook["event"], broken))
    return fixes, attention


def login_action(picture):
    """What to do about one machine's stored Claude login: "ok", "file" or "sign-in". A blanked
    login is replaced with the long-lived token from ~/.claude/config/machine.env; the Mac mini uses the keychain."""
    login = picture.get("login")
    if not login or login.get("keychain") or login.get("stored_ok"):
        return "ok"
    return "file" if login.get("has_token") else "sign-in"


def run(dry_run=False):
    cfg = config()
    state = load(STATE_PATH, {})
    machines = cfg["machines"]
    labels = {side: machines[side]["label"] for side in SIDES}
    lines, attention, notes = [], [], []
    # (side, category, what) for each change, reported once it is known to have been written.
    changes = []
    now = time.time()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {side: pool.submit(remote, machines[side]["ssh"], "probe") for side in SIDES}
    pictures = {}
    for side, future in futures.items():
        try:
            pictures[side] = future.result()
            state.setdefault("last_seen", {})[side] = time.time()
        except Offline as error:
            notes.append("the %s is off or asleep (%s)" % (labels[side], error))
        except Exception as error:  # a probe that ran and broke is a real failure
            attention.append("couldn't read the %s: %s" % (labels[side], error))

    # Hooks are each machine's own, so they are checked wherever the machine is up.
    fixes, hook_attention = hook_problems(pictures, labels)
    attention += hook_attention
    payloads = {side: {} for side in SIDES}
    for side, replace in fixes.items():
        payloads[side]["hooks"] = {"replace": sorted(replace.items())}
        for old, new in sorted(replace.items()):
            changes.append((side, "hooks", "%s: repointed a hook from %s to %s" % (labels[side], old, new)))

    # The stored login is each machine's own, like its hooks, and a lapsed one
    # refuses the test prompt before a hook ever runs, so it is put right first.
    for side in SIDES:
        if side not in pictures:
            continue
        action = login_action(pictures[side])
        if action == "sign-in":
            attention.append("the %s's Claude sign-in has run out and it has no long-lived token of its "
                             "own to fall back on: sign in to Claude there again" % labels[side])
        elif action == "file" and not dry_run:
            try:
                outcome = remote(machines[side]["ssh"], "file-login")
            except Exception as error:
                attention.append("couldn't put the %s's Claude sign-in back: %s" % (labels[side], error))
                continue
            if outcome.get("filed") and outcome.get("stored_ok"):
                lines.append("%s: its stored Claude sign-in had run out, so this machine's long-lived "
                             "token was filed in its place" % labels[side])
            elif not outcome.get("stored_ok"):
                attention.append("the %s's Claude sign-in has run out and filing its long-lived token "
                                 "didn't take: sign in to Claude there again" % labels[side])
        elif action == "file":
            lines.append("would: %s: file this machine's long-lived token as its stored Claude sign-in" % labels[side])

    synced = {}
    if len(pictures) == 2:
        local = state.setdefault("local", {})
        bases = state.setdefault("base", {})
        for category in CATEGORIES:
            current = {side: items(category, pictures[side]) for side in SIDES}
            if any(value is None for value in current.values()):
                # A machine that answered but whose app file can't be found means the app moved
                # its folder, so the comparison stops until the probe looks in the right place.
                for side in SIDES:
                    if current[side] is None and category == "plugins":
                        attention.append("couldn't read the %s's settings.json, so plugins aren't compared" % labels[side])
                    elif current[side] is None:
                        attention.append("couldn't find the Claude app's %s file on the %s (looked in %s), so %ss "
                                         "aren't compared" % (category, labels[side], pictures[side].get("app_dir"),
                                                              NAMES[category]))
                continue
            seen = {side: dict(current[side]) for side in SIDES}
            # A connector that runs on only one machine is that machine's alone.
            if category == "servers":
                for name in list(local):
                    if name not in seen.get(local[name], {}):
                        del local[name]
                seen = {side: {n: v for n, v in seen[side].items() if n not in local} for side in SIDES}
            base = bases.get(category)
            if base is None:
                base = dict(seen["pc"])  # the first run: whatever the PC has differs from the Mac mini, and the Mac mini wins
            final = merge(base, seen["mini"], seen["pc"])
            if category == "servers":
                for name, value in list(final.items()):
                    for side, other in (("mini", "pc"), ("pc", "mini")):
                        if seen[other].get(name) == value and seen[side].get(name) != value and \
                                not portable(value, pictures[side]["os"]):
                            local[name] = other
                            notes.append("connector %s names a path only the %s has, so it stays there" % (
                                name, labels[other]))
                final = {n: v for n, v in final.items() if n not in local}
                current = {side: {n: v for n, v in current[side].items() if n not in local} for side in SIDES}
            for side in SIDES:
                payload = payload_for(category, current[side], final)
                if payload:
                    payloads[side][category] = payload
                    added = [n for n in final if current[side].get(n) != final[n]]
                    removed = [n for n in current[side] if n not in final]
                    if added:
                        changes.append((side, category, "%s: set %s %s" % (
                            labels[side], NAMES[category], describe(category, added))))
                    if removed:
                        changes.append((side, category, "%s: removed %s %s" % (
                            labels[side], NAMES[category], describe(category, removed))))
            synced[category] = final
    else:
        lines.append("only one machine answered, so nothing was synced this hour")

    # applied[side][category] is True once that side holds the merged picture for it.
    applied = {side: {} for side in SIDES}
    for side in SIDES:
        if side not in pictures:
            continue
        settings_part = {k: v for k, v in payloads[side].items() if k not in APP_MANAGED}
        app_part = {k: v for k, v in payloads[side].items() if k in APP_MANAGED}
        for part, mode in ((settings_part, "apply"), (app_part, "apply-app")):
            if not part:
                continue
            if dry_run:
                applied[side].update({k: True for k in part})
                continue
            encoded = base64.b64encode(json.dumps(part).encode()).decode()
            args = [mode, encoded] if mode == "apply" else [mode, str(cfg["restart_idle_minutes"]), encoded]
            try:
                outcome = remote(machines[side]["ssh"], *args, timeout=600)
            except Exception as error:
                attention.append("couldn't write the %s's changes: %s" % (labels[side], error))
                applied[side].update({k: False for k in part})
                continue
            ok = mode == "apply" or outcome.get("applied")
            applied[side].update({k: bool(ok) for k in part})
            if mode == "apply-app" and not ok:
                notes.append("the %s's connector change waits until its Claude app can restart: %s" % (
                    labels[side], outcome.get("why")))
            elif outcome.get("restarted"):
                lines.append("%s: restarted the Claude app so it reads the change" % labels[side])
            elif mode == "apply-app" and outcome.get("restarted") is False:
                attention.append("the %s's Claude app was closed to write a change and didn't reopen" % labels[side])

    for side, category, what in changes:
        if applied[side].get(category):
            lines.append(("would: " if dry_run else "") + what)

    # A side that didn't take the change keeps the old picture, so the next hour does
    # the same merge again instead of reading that side's old copy as its own change.
    for category, final in synced.items():
        if dry_run:
            continue
        if all(applied[side].get(category, True) for side in SIDES):
            state["base"][category] = final

    if "plugins" in synced and "mini" in pictures:
        more_lines, more_attention = all_followers(machines, synced["plugins"], pictures["mini"], dry_run)
        lines += more_lines
        attention += more_attention

    # After the settings writes above, so the setup pass reads settings.json fresh
    # rather than writing over them; before the test prompt, so it tries any hook added.
    held_by = []
    version_lines, version_attention, version_notes = version_pass(
        machines, state, cfg["restart_idle_minutes"], dry_run)
    lines += version_lines
    attention += version_attention
    notes += version_notes
    setup_lines, setup_attention = setup_pass(machines, pictures, dry_run, state, held_by)
    attention = setup_attention + attention  # first, so the status line's 900-character cut keeps it

    if len(pictures) == 2:
        more_attention, more_notes = compare_connectors(pictures, labels)
        attention += more_attention
        notes += more_notes

    if cfg.get("prompt_test") and "pc" in pictures and not dry_run:
        ok, detail = prompt_test(machines["pc"]["ssh"])
        if ok:
            state["prompt_failures"] = 0
            lines.append("PC: a test prompt went through")
        elif ok is False:
            state["prompt_failures"] = 0
            attention.append("the PC blocks prompts: %s" % detail)
        else:
            state["prompt_failures"] = state.get("prompt_failures", 0) + 1
            if state["prompt_failures"] >= cfg["prompt_failures_before_attention"]:
                attention.append("the PC hasn't answered a test prompt %d hours running: %s" % (
                    state["prompt_failures"], detail))
            else:
                notes.append("the PC's test prompt didn't answer: %s" % detail)

    if not dry_run:
        state["last_run"] = now
        save_state(state)

    for line in lines:
        print(line)
    for note in notes:
        print("note: " + note)
    for line in setup_lines:
        print(line)
    summary = "; ".join(lines + notes) or "Mac mini and PC match"
    print("summary: " + summary[:600])
    # A finding exits 0 and goes in the status line: routine-deliver.py treats any non-zero exit as
    # a crash and drops the finding. Only a check that breaks exits non-zero, by raising.
    if attention:
        print("ROUTINE-STATUS: attention " + "; ".join(attention)[:900])
        return 0
    if held_by:
        # The planned report-only run after a reviewed change to skip.txt works as designed,
        # so it says so without opening a ticket. The @setup note keeps it in the log.
        print("ROUTINE-STATUS: ok skip list changed on main (%s): this run only reports" % held_by[0])
        return 0
    print("ROUTINE-STATUS: ok")
    return 0


def main(argv):
    if argv and argv[0] == "show":
        print(json.dumps(load(STATE_PATH, {}), indent=2, sort_keys=True))
        return 0
    return run(dry_run="--dry-run" in argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
