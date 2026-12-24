"""The Claude sync's folder, settings and saved state, and the machines it covers."""

import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
STATE_PATH = os.path.join(BASE, "state.json")
DEFAULTS = {
    "machines": {
        "mac": {"label": "MacBook", "ssh": "trenton-mac"},
        "mini": {"label": "Mac mini", "ssh": "trenton-mini"},
        "pc": {"label": "PC", "ssh": "trentons-desktop"},
        # The Pi runs this, so its own ~/.claude is read without ssh.
        "pi": {"label": "Pi", "ssh": None},
    },
    "restart_idle_minutes": 60,
    "prompt_test": True,
    "prompt_failures_before_attention": 3,
}
SIDES = ("mini", "pc")
# The setup pass copies the Mac mini's ~/.claude to these. The Pi has no Claude app, so it is not in
# SIDES, where every app category would read it as "no file". The MacBook is often closed, so it is not in
# SIDES either: nothing waits on it, and it is brought up to date on the first run that finds it awake.
SETUP_SIDES = ("pi", "pc", "mac")


def load(path, default):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)
    os.replace(tmp, STATE_PATH)


def config():
    merged = json.loads(json.dumps(DEFAULTS))
    user = load(CONFIG_PATH, {})
    for key, value in user.items():
        if key == "machines":
            for side, entry in value.items():
                merged["machines"].setdefault(side, {}).update(entry)
        else:
            merged[key] = value
    return merged
