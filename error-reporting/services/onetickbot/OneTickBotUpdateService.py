#!/usr/bin/env python3
"""Keeps OneTickBot playable on the current OSRS revision: lands RuneLite's release, then builds
and copies the jar to the Mac and the PC. Never starts or stops a game; ends with ROUTINE-STATUS."""
import json
import re
import sys
import time

from OneTickBotBuildService import UPSTREAM, land, pi_build
from OneTickBotCopyService import MAC, WIN, look, mac, reachable, windows
from OneTickBotRemoteService import HOME, HostAway, NetAway, fetch, git, log, run
from OneTickBotStateService import RETRY, backoff, due, load_state, save_state

TICK = HOME / "routine-logs" / "onetickbot-update.tick.json"
JAV_CONFIG = "https://oldschool.runescape.com/jav_config.ws"
METADATA = "https://repo.runelite.net/net/runelite/injected-client/maven-metadata.xml"


def vt(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "0"))


def osrs_revision():
    m = re.search(r"^param=25=(\d+)", fetch(JAV_CONFIG), re.M)
    return int(m.group(1)) if m else None


def runelite_release():
    m = re.search(r"<release>([^<]+)</release>", fetch(METADATA))
    return m.group(1).strip() if m else None


def version_on(ref):
    text = git("show", f"{ref}:gradle.properties").stdout
    m = re.search(r"^project\.build\.version=(\S+)", text, re.M)
    return m.group(1) if m else None


def needs(state, target):
    """Each step still owed and due now. A step that failed waits out its
    backoff, so a stuck update costs one run an hour, not one per tick."""
    main = state.get("main")
    mac, win, pi = state.get("mac", {}), state.get("windows", {}), state.get("pi", {})
    owed = {
        # First, so a jar found lost is copied again in the same pass.
        "look": bool(mac.get("dist_hash") or win.get("hash")),
        "land": vt(target) > vt(main),
        "pi": pi.get("sha") != state.get("main_sha"),
        # The jar's own hash is the proof the Mac has it, so nothing else can leave the step owed.
        "mac": mac.get("dist_hash") != pi.get("hash"),
        "windows": win.get("version") != main,
    }
    return [step for step, owe in owed.items() if owe and due(state, step)]


def observe(state):
    revision = osrs_revision()
    if revision and revision != state.get("osrs_revision"):
        if state.get("osrs_revision"):
            log(f"OSRS moved from revision {state['osrs_revision']} to {revision}")
        state["osrs_revision"], state["osrs_changed_at"] = revision, time.time()
    # Left by the old develop-then-release flow and by the Mac build that used to run here;
    # nothing reads them now, and a held complaint must not outlive the step that wrote it.
    for key in ("develop", "develop_sha", "release_held"):
        state.pop(key, None)
    for key in ("held", "conflict", "failing_since", "told", "version"):
        state.get("mac", {}).pop(key, None)
    state.get("windows", {}).pop("source", None)
    state.get("next", {}).pop("release", None)
    git("fetch", "-q", "origin", "main")
    state["main"] = version_on("origin/main")
    state["main_sha"] = git("rev-parse", "origin/main").stdout.strip()
    release = runelite_release()
    tagged = run(["git", "ls-remote", "--tags", UPSTREAM, f"refs/tags/runelite-parent-{release}"],
                 check=False).stdout.strip()
    # Maven can carry a release a few minutes before its tag reaches GitHub, and
    # without the tag there is nothing to diff: wait for it.
    if release and tagged and vt(release) > vt(state.get("target")):
        state["target"] = release
    return max([state.get("target"), state["main"]], key=vt)


STEPS = {"look": RETRY, "land": 2 * 3600, "pi": 3600, "mac": RETRY, "windows": RETRY}
# The heartbeat catches a Pi that is offline, not one that is up but cannot reach RuneLite, the OSRS
# config or GitHub; past this long blind a game update could land unseen, so the run says so.
BLIND_LIMIT = 6 * 3600


def main():
    tick_only = "--tick" in sys.argv
    state = load_state()
    try:
        target = observe(state)
    except NetAway as e:
        # Logged and quiet at first: a short outage mends itself, and the heartbeat workflow
        # already tickets a Pi that is offline. Past BLIND_LIMIT the tick starts a pass, which
        # reports attention through the runner until a tick sees the internet again.
        blind = state.setdefault("net_blind_since", time.time())
        save_state(state)
        waited = int(time.time() - blind)
        log(f"the internet did not answer ({e}); blind for {waited // 60}m, "
            "the next tick looks again")
        if tick_only:
            sys.exit(0 if waited >= BLIND_LIMIT else 3)
        if waited >= BLIND_LIMIT:
            print(f"ROUTINE-STATUS: attention OneTickBot update has not reached RuneLite, the OSRS "
                  f"config or GitHub for over {BLIND_LIMIT // 3600} hours, so a game update would go "
                  "unseen")
        else:
            print("ROUTINE-STATUS: ok")
        sys.exit(0)
    state.pop("net_blind_since", None)
    owed = needs(state, target)
    TICK.parent.mkdir(exist_ok=True)
    TICK.write_text(json.dumps({"at": time.time(), "osrs": state.get("osrs_revision"), "runelite": target,
                                "main": state.get("main"), "owed": owed}))
    save_state(state)
    if tick_only:
        sys.exit(0 if owed else 3)

    state.pop("attention", None)
    step = None
    done = set()
    try:
        # Owed is asked again after every step: landing an update is what makes
        # the builds and both machines owed in the same run.
        while True:
            todo = [s for s in needs(state, target) if s not in done]
            if not todo:
                break
            step = todo[0]
            done.add(step)
            try:
                if step == "look":
                    look(state)
                elif step == "land":
                    land(state["main"], target, state.get("osrs_revision"), state)
                    state["main"] = version_on("origin/main")
                    state["main_sha"] = git("rev-parse", "origin/main").stdout.strip()
                elif step == "pi":
                    pi_build(state)
                else:
                    host = MAC if step == "mac" else WIN
                    if not reachable(host):
                        log(f"{step} is asleep or away; trying again shortly")
                        backoff(state, step, RETRY)
                        continue
                    (mac if step == "mac" else windows)(state["main"], state)
            except (HostAway, NetAway) as e:
                # A machine can sleep between the check and the step's ssh. Going away mid-step
                # is not news: the step keeps its progress and is owed again next tick.
                gone = ("is asleep or away" if isinstance(e, HostAway)
                        else "could not get out to the internet")
                log(f"{step} {gone} ({e}); trying again shortly")
                backoff(state, step, RETRY)
                save_state(state)
                continue
            save_state(state)
    except Exception as e:  # noqa: BLE001 - everything a run can hit ends in one status line
        backoff(state, step, STEPS.get(step, 3600))
        save_state(state)
        log(f"{step} failed: {e}")
        print(f"ROUTINE-STATUS: attention OneTickBot update ({step}, RuneLite {target}) stopped: "
              f"{str(e).splitlines()[0][:300]}")
        sys.exit(1)
    save_state(state)
    # A jar that keeps being removed stays on the pass's line while it stands. A repeated line is the
    # same standing complaint to routine-deliver.py, so it is not sent again.
    attention = state.get("attention")
    if attention:
        print(f"ROUTINE-STATUS: attention {attention}")
    else:
        print("ROUTINE-STATUS: ok")


if __name__ == "__main__":
    main()
