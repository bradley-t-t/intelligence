#!/usr/bin/env python3
"""Reads one machine's Claude setup or writes a change to it. claude_sync.py sends it over ssh with PROBE_MODULES in
front, so it and they use only the standard library and nothing newer than Python 3.9 (the Mac's /usr/bin/python3)."""

import base64
import json
import os
import sys
import time

from ClaudeProbeApplyService import apply
from ClaudeProbeConnectorService import connectors_from_log, extensions
from ClaudeProbeFolderService import count, follow, rename
from ClaudeProbeHookService import check_hooks
from ClaudeProbeLoginService import file_login, login_state
from ClaudeProbeMachineService import HOME, WINDOWS, app_dir, app_started, read_json
from ClaudeProbeRestartService import apply_app, quiet
from ClaudeProbeSetupListService import setup_list, setup_pack
from ClaudeProbeSetupWriteService import setup_apply
from ClaudeProbeVersionService import keep_current


def probe():
    app = app_dir()
    config = read_json(os.path.join(app, "claude_desktop_config.json"))
    settings_path = os.path.join(HOME, ".claude", "settings.json")
    held = read_json(settings_path)
    settings = held if isinstance(held, dict) else {}
    toggles = read_json(os.path.join(app, "mcp-user-tool-toggles.json"))
    return {
        "os": "win32" if WINDOWS else sys.platform,
        "home": HOME,
        "app_dir": app,
        "servers": None if config is None else (config.get("mcpServers") or {}),
        "toggles": None if toggles is None else (toggles.get("owners") or {}),
        # None when the file is there but can't be read, so the merge never takes it for every plugin turned off.
        "plugins": None if not isinstance(held, dict) and os.path.exists(settings_path) else {
            k: v for k, v in (settings.get("enabledPlugins") or {}).items() if v is True},
        "marketplaces": settings.get("extraKnownMarketplaces") or {},
        "hooks": check_hooks(settings),
        "connectors": connectors_from_log(),
        "extensions": extensions(app),
        "app_started": app_started(),
        "login": login_state(),
        "at": time.time(),
    }


def payload_in():
    """The payload claude_sync.py put at the top of this source, or {}."""
    encoded = globals().get("SETUP_PAYLOAD")
    return json.loads(base64.b64decode(encoded).decode("utf-8")) if encoded else {}


def main(argv):
    mode = argv[0] if argv else "probe"
    if mode == "probe":
        result = probe()
    elif mode == "apply":
        result = apply(json.loads(base64.b64decode(argv[1]).decode("utf-8")))
    elif mode == "apply-app":
        result = apply_app(json.loads(base64.b64decode(argv[2]).decode("utf-8")), int(argv[1]))
    elif mode == "quiet":
        result = {"why": quiet(int(argv[1]) if len(argv) > 1 else 60)}
    elif mode == "file-login":
        result = file_login()
    elif mode == "setup-list":
        result = setup_list(payload_in().get("skip") or [], payload_in().get("notes"))
    elif mode == "setup-pack":
        result = setup_pack(payload_in().get("paths") or [], payload_in().get("notes"))
    elif mode == "setup-apply":
        result = setup_apply(payload_in())
    elif mode == "keep-current":
        result = keep_current(payload_in())
    elif mode == "folder-count":
        result = count()
    elif mode == "folder-follow":
        result = follow()
    elif mode == "folder-rename":
        result = rename(payload_in()["pairs"], payload_in().get("dry", True))
    else:
        sys.stderr.write("usage: probe.py probe | apply <b64json> | apply-app <minutes> <b64json> | "
                         "quiet [minutes] | file-login | setup-list | setup-pack | setup-apply | keep-current | "
                         "folder-count | folder-follow | folder-rename\n")
        return 64
    sys.stdout.write("@claude-sync " + json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
