"""The connectors the Claude app hands its sessions, read from its log, and its extensions."""

import glob
import os
import re
import time

from ClaudeProbeMachineService import HOME, WINDOWS, app_dir, read_json

# How far back from the newest session other sessions' connector lists still count: long enough
# that one odd session can't speak for the machine, short enough to catch a lost connector in a day.
CONNECTOR_WINDOW = 6 * 3600


def log_files():
    if WINDOWS:
        local = os.environ.get("LOCALAPPDATA", os.path.join(HOME, "AppData", "Local"))
        dirs = [os.path.join(local, "Claude", "logs"), os.path.join(app_dir(), "logs"),
                os.path.join(os.environ.get("APPDATA", ""), "Claude", "logs")]
    else:
        dirs = [os.path.join(HOME, "Library", "Logs", "Claude")]
    files = [os.path.join(d, "main.log") for d in dirs if os.path.exists(os.path.join(d, "main.log"))]
    return sorted(set(files), key=os.path.getmtime, reverse=True)


REPLACE_LINE = re.compile(r"replaceRemoteMcpServers:\s*sessionId=(\S+?),\s*serverCount=(\d+)")


def stamp(line):
    """The epoch time a log line was written, by this machine's clock."""
    try:
        return time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None


def reconcile_block(lines, start):
    """One reconcileRemoteMcpServers block: the names in it and the time it was written."""
    names = []
    for line in lines[start + 1:start + 80]:
        names += re.findall(r"'([^']+)'", line)
        if "[length]" in line or line.strip().startswith("]"):
            break
    return set(names) - {"serverNames"}, stamp(lines[start])


def session_of(lines, start):
    """The session a reconcile block belongs to: the id is only on the replace line, so the block
    goes to the nearest replace line above it."""
    for i in range(start - 1, max(-1, start - 6), -1):
        if "reconcileRemoteMcpServers" in lines[i]:
            break
        found = REPLACE_LINE.search(lines[i])
        if found:
            return found.group(1)
    return None


def account_connectors(lines):
    """What the backend last handed this app, and the most it ever did. 0 after a higher count means
    the app lost the account's connectors, not that the account has none."""
    last, most = None, 0
    for line in lines:
        found = REPLACE_LINE.search(line)
        if not found:
            continue
        count = int(found.group(2))
        most = max(most, count)
        last = {"count": count, "at": stamp(line), "when": line[:16]}
    if last is None:
        return None
    last["most"] = most
    return last


def connectors_from_log():
    """The connector names this app hands its Code sessions, and when it last did. Every session's
    last block within CONNECTOR_WINDOW of the newest counts, since sessions can get different lists."""
    # Only the newest log: an older build's log elsewhere holds a list months old.
    for path in log_files()[:1]:
        try:
            with open(path, "rb") as handle:
                handle.seek(max(0, os.path.getsize(path) - 6 * 1024 * 1024))
                lines = handle.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return None
        starts = [i for i, line in enumerate(lines) if "reconcileRemoteMcpServers" in line]
        # A log with no list still gives the account's connector count, with names None.
        if not starts:
            return {"names": None, "at": None, "sessions": 0, "log": path, "account": account_connectors(lines)}
        blocks = [reconcile_block(lines, start) for start in starts]
        stamps = [at for _, at in blocks if at is not None]
        newest = max(stamps) if stamps else None
        # Last block per session; a block whose session can't be read is its own.
        latest = {}
        for start, (block_names, at) in zip(starts, blocks):
            if newest is not None and (at is None or newest - at > CONNECTOR_WINDOW):
                continue
            who = session_of(lines, start)
            latest[who if who is not None else "block:%d" % start] = block_names
        names = set()
        for block_names in latest.values():
            names |= block_names
        return {"names": sorted(names), "at": newest, "sessions": len(latest), "log": path,
                "account": account_connectors(lines)}
    return None


def extensions(app):
    out = []
    for manifest in sorted(glob.glob(os.path.join(app, "Claude Extensions", "*", "manifest.json"))):
        ext_id = os.path.basename(os.path.dirname(manifest))
        data = read_json(manifest, {}) or {}
        settings = read_json(os.path.join(app, "Claude Extensions Settings", ext_id + ".json"), {}) or {}
        out.append({"id": ext_id, "name": data.get("display_name") or data.get("name") or ext_id,
                    "platforms": (data.get("compatibility") or {}).get("platforms"),
                    "enabled": settings.get("isEnabled", True)})
    return out
