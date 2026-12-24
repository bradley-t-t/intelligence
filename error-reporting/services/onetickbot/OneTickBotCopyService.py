"""Copies the OneTickBot jar to the Mac and the PC, and checks that each still has the one it was sent."""
import shlex
import time
from pathlib import Path

from OneTickBotBuildService import jar_version
from OneTickBotRemoteService import HostAway, log, run, scp, ssh
from OneTickBotStateService import RETRY, backoff

MAC = "trenton-mac"
MAC_DIST = "/Users/trentontaylor/.runelite/onetickbot-dist"
WIN = "trentons-desktop"
WIN_DIR = "AppData/Local/OneTickBot"
# How often the run reads the jar each machine really has, and how many losses of one jar in
# LOST_WINDOW make a ticket: one lost jar is copied again quietly, a jar that keeps going is news.
LOOK_EVERY = 3600
LOST_WINDOW, LOST_TOLD = 7 * 86400, 2


def mac(target, state):
    """Puts the jar main built where the Mac's launcher finds it, and reads it back.

    The routine never writes to the Mac's checkout. That checkout is where the game is worked on,
    so it carries commits and edits of its own and drifts from main by design; a release is a diff
    against main's history and cannot be patched onto a tree that has moved. The launcher starts
    whichever of the two jars is on the newer RuneLite, so the copy below is what the Mac logs in
    with once a game update has left the checkout's own build unable to."""
    m = state.setdefault("mac", {})
    pi = state.get("pi", {})
    if not pi.get("hash"):
        return
    if m.get("dist_hash") != pi["hash"]:
        dist = shlex.quote(MAC_DIST)
        ssh(MAC, f"mkdir -p {dist}")
        scp(pi["jar"], f"{MAC}:{MAC_DIST}/OneTickBot.jar.part", timeout=900)
        ssh(MAC, f"mv -f {dist}/OneTickBot.jar.part {dist}/OneTickBot.jar")
        got = ssh(MAC, f"shasum -a 256 {dist}/OneTickBot.jar").stdout.split()
        if not got or got[0].lower() != pi["hash"]:
            raise RuntimeError("the Mac's copy does not match the jar sent")
        m["dist_hash"] = pi["hash"]
        log(f"the Mac has the {pi['version']} jar")


def windows(target, state):
    w = state.setdefault("windows", {})
    if w.get("version") == target:
        return
    jar = Path(state["pi"]["jar"])
    if jar_version(jar) != target:
        raise RuntimeError(f"{jar.name} is not on {target}")
    want = run(["sha256sum", str(jar)]).stdout.split()[0]
    scp(jar, f"{WIN}:{WIN_DIR}/OneTickBot.jar.part", timeout=1800)
    script = (f"$d=Join-Path $env:LOCALAPPDATA 'OneTickBot'; Move-Item -Force (Join-Path $d 'OneTickBot.jar.part') "
              f"(Join-Path $d 'OneTickBot.jar'); (Get-FileHash (Join-Path $d 'OneTickBot.jar') -Algorithm SHA256).Hash")
    enc = __import__("base64").b64encode(script.encode("utf-16-le")).decode()
    got = ssh(WIN, f"powershell -NoProfile -EncodedCommand {enc}", timeout=300).stdout
    if want.upper() not in got.upper():
        raise RuntimeError("the Windows copy does not match the jar sent")
    w.update(version=target, hash=want)
    log(f"Windows has the jar on {target}")


def win_jar_hash():
    """The hash of the jar the PC really has, or None when it has none."""
    script = ("$f=Join-Path $env:LOCALAPPDATA 'OneTickBot\\OneTickBot.jar'; "
              "if (Test-Path $f) { (Get-FileHash $f -Algorithm SHA256).Hash } else { 'MISSING' }")
    enc = __import__("base64").b64encode(script.encode("utf-16-le")).decode()
    out = ssh(WIN, f"powershell -NoProfile -EncodedCommand {enc}", timeout=120).stdout.split()
    if not out:
        raise RuntimeError("the PC printed nothing when asked for its jar's hash")
    return None if out[-1] == "MISSING" else out[-1].lower()


def look(state):
    """Reads each machine's jar against what was sent: a lost or changed jar clears the record, so
    this pass resends it. LOST_TOLD losses in LOST_WINDOW are raised: something keeps removing it."""
    m, w = state.setdefault("mac", {}), state.setdefault("windows", {})
    found, away_from = [], False
    if m.get("dist_hash"):
        if reachable(MAC):
            out = ssh(MAC, f"shasum -a 256 {shlex.quote(MAC_DIST)}/OneTickBot.jar 2>/dev/null",
                      check=False).stdout.split()
            have = out[0].lower() if out else None
            if m.get("dist_hash") and have != m["dist_hash"]:
                found.append(("mac-fallback", "the Mac's fallback jar is " + ("gone" if not have else "not the one sent")))
                m.pop("dist_hash")
                state.get("next", {}).pop("mac", None)
        else:
            away_from = True
    if w.get("hash"):
        if reachable(WIN):
            have = win_jar_hash()
            if have != w["hash"].lower():
                found.append(("pc", "the PC's jar is " + ("gone" if not have else "not the one sent")))
                w.pop("hash")
                w.pop("version", None)
                state.get("next", {}).pop("windows", None)
        else:
            away_from = True
    now = time.time()
    lost = state.setdefault("lost", {})
    for key, said in found:
        lost[key] = [t for t in lost.get(key, []) if now - t < LOST_WINDOW][-4:] + [now]
        log(f"look: {said}; the copy is owed again")
    told = state.setdefault("lost_told", {})
    again = [key for key, times in lost.items()
             if len([t for t in times if now - t < LOST_WINDOW]) >= LOST_TOLD and now - told.get(key, 0) > LOST_WINDOW]
    if again:
        # Told once a window per jar: each loss was already put right by copying the jar again, so only a
        # jar that keeps going is news.
        told.update({key: now for key in again})
        state["attention"] = (f"The OneTickBot jar keeps going missing or being replaced on {', '.join(sorted(again))}: "
                              f"each time it was copied again, but something there keeps removing it, so that "
                              f"machine can be left with no playable client until the next hourly look.")
    state["looked"] = {"at": now, "found": [said for _, said in found]}
    backoff(state, "look", RETRY if away_from else LOOK_EVERY)
    if not found:
        log("look: every machine has the jar it was sent" + (" (one was away)" if away_from else ""))


def reachable(host):
    try:
        return ssh(host, "echo ok", timeout=40, check=False).returncode == 0
    except HostAway:
        return False
