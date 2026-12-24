"""This machine's stored Claude login, and filing its long-lived token when that login has lapsed."""

import json
import os
import sys
import time

from ClaudeProbeMachineService import HOME, read_bytes, read_json

# Each machine's long-lived `claude setup-token` sign-in, and the file Claude Code reads its login
# from. macOS keeps the login in the keychain, so that file is left alone there.
MACHINE_ENV = os.path.join(HOME, ".claude", "config", "machine.env")
CREDENTIALS = os.path.join(HOME, ".claude", ".credentials.json")
TOKEN_NAME = "CLAUDE_CODE_OAUTH_TOKEN"
# A setup-token has no expiry, so one is filed a year out:
# nothing tries to refresh it, and a revoked token still shows up as a refused call.
TOKEN_LIFETIME = 365 * 24 * 3600
# A login with less than this left is replaced rather than handed to a turn.
TOKEN_MARGIN = 6 * 3600


def machine_token():
    """This machine's long-lived Claude sign-in, from the environment or machine.env.
    Returned only within this process; the probe never prints it."""
    found = (os.environ.get(TOKEN_NAME) or "").strip()
    if found:
        return found
    try:
        with open(MACHINE_ENV) as handle:
            for line in handle:
                line = line.strip()
                if line.startswith("#") or "=" not in line:
                    continue
                name, value = line.split("=", 1)
                if name.strip() == TOKEN_NAME:
                    return value.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def login_state():
    """Whether a `claude -p` here would authenticate, and whether a lapse can be repaired."""
    stored = read_json(CREDENTIALS, {}) or {}
    oauth = stored.get("claudeAiOauth") or {}
    expires = (oauth.get("expiresAt") or 0) / 1000.0
    return {
        "keychain": sys.platform == "darwin",
        "stored_ok": bool(oauth.get("accessToken")) and expires - time.time() > TOKEN_MARGIN,
        "expires": expires,
        "has_token": bool(machine_token()),
    }


def file_login():
    """Files this machine's long-lived token as the stored login when Claude Code has blanked a
    lapsed one. The rest of the file (the connectors' own OAuth) is kept, and one saved meanwhile is read again."""
    for _ in range(3):
        raw = read_bytes(CREDENTIALS)
        state = login_state()
        if state["keychain"] or state["stored_ok"] or not state["has_token"]:
            break
        try:
            stored = (json.loads(raw.decode("utf-8")) if raw else {}) or {}
        except ValueError:
            # Perhaps half saved. The connectors' sign-ins in it can't be read, so it is left as it is.
            continue
        oauth = stored.get("claudeAiOauth") or {}
        oauth["accessToken"] = machine_token()
        oauth["expiresAt"] = int((time.time() + TOKEN_LIFETIME) * 1000)
        oauth.setdefault("refreshToken", "")
        stored["claudeAiOauth"] = oauth
        tmp = CREDENTIALS + ".claude-sync.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            try:
                os.fchmod(handle.fileno(), 0o600)
            except (AttributeError, OSError):  # Windows has no fchmod
                pass
            json.dump(stored, handle)
        if read_bytes(CREDENTIALS) != raw:
            os.remove(tmp)
            continue
        os.replace(tmp, CREDENTIALS)
        state = login_state()
        state["filed"] = True
        return state
    state = login_state()
    state["filed"] = False
    return state
