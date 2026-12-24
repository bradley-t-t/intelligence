"""Writes one machine's connectors, tool switches, plugins and hook repairs, each file copied aside first."""

import glob
import json
import os
import shutil
import time

from ClaudeProbeMachineService import HOME, app_dir, read_json

# Copies of a file this service is about to rewrite, kept together and never beside the file.
BACKUP_DIR = os.path.join(HOME, ".claude", "backups", "setup")
KEEP_BACKUPS = 3


def backup(path, stamp):
    base = os.path.join(BACKUP_DIR, os.path.basename(path) + ".")
    if os.path.exists(path) and not os.path.exists(base + stamp):
        os.makedirs(BACKUP_DIR, exist_ok=True)
        shutil.copy2(path, base + stamp)
    old = sorted(glob.glob(glob.escape(base) + "[0-9]*"))
    for extra in old[:-KEEP_BACKUPS]:
        try:
            os.remove(extra)
        except OSError:
            pass


def write_json(path, data, stamp):
    """Writes JSON with the file's own line endings and final newline kept: LF stays LF
    on Windows too, where text mode would have turned every line into CRLF."""
    backup(path, stamp)
    try:
        with open(path, "rb") as handle:
            old = handle.read()
    except OSError:
        old = b"\n"
    eol = "\r\n" if b"\r\n" in old else "\n"
    text = json.dumps(data, indent=2, ensure_ascii=False).replace("\n", eol)
    if old.endswith(b"\n"):
        text += eol
    tmp = path + ".claude-sync.tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    os.replace(tmp, path)


def apply(payload):
    """Writes one machine's share of a sync. Each file is read fresh, changed only where the
    payload says, and copied aside first, so a bad write can be undone by hand."""
    stamp = time.strftime("%Y%m%d%H%M%S")
    app = app_dir()
    done = {}

    servers = payload.get("servers")
    if servers:
        path = os.path.join(app, "claude_desktop_config.json")
        config = read_json(path, {}) or {}
        table = config.setdefault("mcpServers", {})
        for name in servers.get("remove", []):
            table.pop(name, None)
        table.update(servers.get("set", {}))
        write_json(path, config, stamp)
        done["servers"] = sorted(table)

    toggles = payload.get("toggles")
    if toggles:
        path = os.path.join(app, "mcp-user-tool-toggles.json")
        data = read_json(path, {"v": 3, "owners": {}}) or {"v": 3, "owners": {}}
        owners = data.setdefault("owners", {})
        for owner, entries in toggles.get("set", {}).items():
            owners[owner] = entries
        write_json(path, data, stamp)
        done["toggles"] = owners

    plugins, hooks = payload.get("plugins"), payload.get("hooks")
    if plugins or hooks:
        path = os.path.join(HOME, ".claude", "settings.json")
        settings = read_json(path, {}) or {}
        if plugins:
            enabled = settings.setdefault("enabledPlugins", {})
            for name in plugins.get("remove", []):
                enabled.pop(name, None)
            enabled.update(plugins.get("set", {}))
            if not enabled:
                settings.pop("enabledPlugins", None)
            for name, entry in (plugins.get("marketplaces") or {}).items():
                settings.setdefault("extraKnownMarketplaces", {}).setdefault(name, entry)
            done["plugins"] = sorted(enabled)
        if hooks:
            changed = 0
            for groups in (settings.get("hooks") or {}).values():
                for group in groups or []:
                    for hook in group.get("hooks") or []:
                        for old, new in hooks.get("replace", []):
                            if old in hook.get("command", ""):
                                hook["command"] = hook["command"].replace(old, new)
                                changed += 1
                            if any(old in a for a in hook.get("args") or []):
                                hook["args"] = [a.replace(old, new) for a in hook["args"]]
                                changed += 1
            done["hooks"] = changed
        write_json(path, settings, stamp)
    return done
