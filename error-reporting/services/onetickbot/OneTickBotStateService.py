"""Keeps what the OneTickBot update knows between passes, and when each step may be tried again."""
import json
import time

from OneTickBotRemoteService import ROOT

STATE = ROOT / "state.json"
RETRY = 15 * 60


def load_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(STATE)


def backoff(state, step, seconds):
    state.setdefault("next", {})[step] = time.time() + seconds


def due(state, step):
    return time.time() >= state.get("next", {}).get(step, 0)
