#!/usr/bin/env python3
"""Keeps Syntax in step with the AI services it talks to. Reads what each one says it accepts, and when that
changed has it written down, changes Syntax to match, proves it and releases it. Ends with ROUTINE-STATUS."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

from SyntaxProviderConstants import BLIND_DAYS, GROWING, ROUNDS, TRIES
from SyntaxProviderLandService import fresh_checkout, land, refused, run
from SyntaxProviderProbeService import probe
from SyntaxProviderReadService import PAGE_FOLDER, ROOT, SOURCES
from SyntaxProviderTurnService import ACCEPTED, fix, proven, read_pages

SEEN = ROOT / "seen"
STATE = ROOT / "state.json"
KEPT_LINES = 1000


def write(path, text):
    beside = path.with_suffix(".new")
    beside.write_text(text)
    beside.replace(path)


def read_source(name):
    try:
        return name, SOURCES[name][1](), None
    except Exception as error:  # noqa: BLE001  a source that fails is counted, and the others are still read
        return name, [], f"{type(error).__name__}: {error}"[:200]


def compare(state):
    """The lines each source has now, and what changed since the last ones that were dealt with."""
    now, changes, blind = {}, {}, state.setdefault("blind", {})
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(read_source, SOURCES))
    for name, lines, fault in answers:
        path = SEEN / f"{name}.txt"
        old = path.read_text().splitlines() if path.exists() else []
        if name in GROWING and not fault:
            lines = [*old, *(line for line in lines if line not in set(old))][-KEPT_LINES:]
        elif not fault and (not lines or len(lines) * 2 < len(old)):
            fault = f"{len(lines)} lines about settings where there were {len(old)}"
        if fault:
            blind[name] = blind.get(name, 0) + 1
            print(f"{name} could not be read, day {blind[name]}: {fault}")
            continue
        blind.pop(name, None)
        now[name] = lines
        gone = [] if name in GROWING else sorted(set(old) - set(lines))
        new = sorted(set(lines) - set(old))
        if gone or new:
            changes[name] = [f"- {line}" for line in gone] + [f"+ {line}" for line in new]
    return now, changes


def settle(changes):
    """Brings Syntax in line with the changes. Returns the version released, or None when none was needed."""
    text = "\n\n".join(f"## {name} ({SOURCES[name][0]})\n" + "\n".join(lines[:400]) for name, lines in changes.items())
    before = json.loads(ACCEPTED.read_text()) if ACCEPTED.exists() else {}
    checkout = fresh_checkout()
    accepted, verdict = read_pages(text, before, checkout)
    if accepted == before:
        return None, accepted, verdict
    faults = proven(probe(checkout, accepted), accepted, checkout)
    for attempt in range(ROUNDS):
        if not faults:
            break
        print(f"round {attempt + 1}: {len(faults)} faults, such as {faults[0]['text']}", flush=True)
        fix(checkout, text, faults)
        why = refused()
        faults = [{"text": f"This change may not go out: {why}"}] if why else proven(probe(checkout, accepted), accepted, checkout)
    if faults:
        raise RuntimeError(f"Syntax still differs from the services after {ROUNDS} rounds: {faults[0]['text']}")
    if not run("git", "status", "--porcelain"):
        return None, accepted, verdict
    return land(sorted({SOURCES[name][0] for name in changes} - {"Syntax"}) or ["AI services", "commands"]), accepted, verdict


def answer(changes, now, state):
    """Deals with the changes, and remembers the pages as they are only once that worked. Returns a complaint."""
    names = ", ".join(changes) if len(changes) < 4 else f"{len(changes)} sources"
    digest = hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()[:16]
    tries = state["tries"][1] if state.get("tries", [None])[0] == digest else 0
    if tries >= TRIES:
        return f"a change at {names} was tried {TRIES} times and is not in Syntax: {state.get('why')}"
    state["tries"] = [digest, tries + 1]
    write(STATE, json.dumps(state, indent=1))
    try:
        version, accepted, verdict = settle(changes)
    except Exception as error:  # noqa: BLE001  every way a run can fail ends in one status line
        state["why"] = " ".join(str(error).split())[:300]
        return f"Syntax could not be brought in line with a change at {names}: {state['why']}"
    write(ACCEPTED, json.dumps(accepted, indent=1, sort_keys=True))
    for name, lines in now.items():
        write(SEEN / f"{name}.txt", "\n".join(lines))
    state["beyond"] = state.get("beyond", []) + verdict.get("beyond_the_list", [])
    state.pop("tries")
    state.pop("why", None)
    print(f"released {version}" if version else "nothing in Syntax had to change")
    return None


def main():
    for folder in (SEEN, PAGE_FOLDER):
        folder.mkdir(parents=True, exist_ok=True)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    now, changes = compare(state)
    complaints = [f"{name} has not been readable for {days} days, so a change there would go unseen"
                  for name, days in state["blind"].items() if days >= BLIND_DAYS]
    if changes:
        print(f"changed: {', '.join(changes)}", flush=True)
        complaints.append(answer(changes, now, state))
    else:
        print(f"nothing changed at {len(now)} sources")
    # The probe cannot prove these, so a repair turn works them and then empties the list.
    if state.get("beyond"):
        complaints.append(f"Syntax needs work beyond its settings, then empty \"beyond\" in {STATE}: "
                          + "; ".join(state["beyond"]))
    write(STATE, json.dumps(state, indent=1))
    said = "; ".join(filter(None, complaints))
    print(f"ROUTINE-STATUS: attention {said[:900]}" if said else "ROUTINE-STATUS: ok")


if __name__ == "__main__":
    main()
