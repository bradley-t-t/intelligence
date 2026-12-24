"""Finds what was written on a machine since it last matched the Mac mini, so a copy never overwrites it,
and takes a lesson written there back to the Mac mini."""

import base64
import difflib
import hashlib
import os
import time

from ClaudeSyncRemoteService import remote
from ClaudeSyncSourceService import AGREED_DIR, NEVER_COPIED, SECTION, source_file, write_by_rename

LESSONS = "lessons.md"


def fingerprints(listing):
    """A machine's files and CLAUDE.md sections as name -> hash, sections under SECTION."""
    out = {rel: info["sha"] for rel, info in (listing.get("files") or {}).items() if rel not in NEVER_COPIED}
    out.update((SECTION + heading, info["sha"]) for heading, info in (listing.get("sections") or {}).items())
    return out


def record_synced(synced, source, listing):
    """Keeps, per file and per CLAUDE.md section, the hash the machine and the Mac mini last agreed
    on. What neither has any more is dropped, so the record never outgrows the two lists."""
    mac, here = fingerprints(source), fingerprints(listing)
    for name in list(synced):
        if name not in mac and name not in here:
            del synced[name]
    for name, sha in mac.items():
        if here.get(name) == sha:
            synced[name] = sha
            keep_agreed(name, sha)


def keep_agreed(rel, sha):
    blob = os.path.join(AGREED_DIR, sha)
    if rel.startswith(SECTION) or os.path.isfile(blob):
        return
    try:
        with open(source_file(rel), "rb") as handle:
            data = handle.read()
    except OSError:
        return
    if hashlib.sha256(data).hexdigest() == sha:
        write_by_rename(blob, data)


def prune_agreed(state):
    """Drops every agreed copy no machine's record still names, so the folder never outgrows the record."""
    wanted = {sha for record in state.get("setup", {}).get("synced", {}).values() for sha in record.values()}
    for name in os.listdir(AGREED_DIR) if os.path.isdir(AGREED_DIR) else []:
        if name not in wanted:
            os.remove(os.path.join(AGREED_DIR, name))


def written_here(name, target, synced):
    """Whether a file or CLAUDE.md section on the machine changed since it last matched the Mac mini: an edit
    made there, which the Mac mini's copy never writes over. A lessons file counts even if never matched."""
    here = fingerprints(target)
    if name not in here or name in NEVER_COPIED:
        return False
    # All of a lessons file's lines were learned on the machine.
    if name.split("/")[-1] == LESSONS and not name.startswith(SECTION):
        return here[name] != synced.get(name)
    return name in synced and here[name] != synced[name]


def nothing_lost(here, mac, base=None):
    """Whether writing the Mac mini's copy over the machine's loses nothing written there: an older Mac mini copy
    put on the machine by hand, not an edit. With the copy both last agreed on, every line the machine
    added is in the Mac mini's and none it took out is; without it, the Mac mini's holds all of the machine's in order."""
    if base is not None:
        h, m, b = set(here.splitlines()), set(mac.splitlines()), set(base.splitlines())
        return h - b <= m and not (b - h) & m
    opcodes = difflib.SequenceMatcher(None, here.splitlines(True), mac.splitlines(True), autojunk=False).get_opcodes()
    return all(tag in ("equal", "insert") for tag, *_ in opcodes)


def superseded(host, source, target, diff, synced):
    """Names written_here would keep whose Mac mini copy loses nothing of the machine's, read off the machine."""
    files = source.get("files") or {}
    held = [rel for rel in sorted((set(diff[0]) | set(diff[1])) & set(files)) if written_here(rel, target, synced)]
    if not held:
        return set()
    packed = remote(host, "setup-pack", payload={"paths": held})
    out = set()
    for rel in held:
        try:
            with open(source_file(rel), "rb") as handle:
                mac = handle.read().decode("utf-8", "replace")
        except OSError:
            continue
        try:
            with open(os.path.join(AGREED_DIR, synced.get(rel) or "-"), "rb") as handle:
                base = handle.read().decode("utf-8", "replace")
        except OSError:
            base = None
        if rel in packed and nothing_lost(base64.b64decode(packed[rel]).decode("utf-8", "replace"), mac, base):
            out.add(rel)
    return out


def lift_lessons(host, mini_host, source, kept, synced):
    """Copies to the Mac mini each kept lessons file whose Mac mini copy is still the one both last agreed on:
    the machine's copy is then the only change, and a run there wrote it. Returns the names written, which
    the Pi's copy of the Mac mini's list now carries, so the next machine waits on them like any fresh edit."""
    files = source.get("files") or {}
    todo = [rel for rel in kept if not rel.startswith(SECTION) and rel.split("/")[-1] == LESSONS
            and rel in files and synced.get(rel) == files[rel]["sha"]]
    if not todo:
        return []
    packed = remote(host, "setup-pack", payload={"paths": todo})
    sending = {rel: base64.b64decode(packed[rel]) for rel in todo if rel in packed}
    if not sending:
        return []
    done = remote(mini_host, "setup-apply", timeout=600, payload={
        "files": {rel: {"b64": base64.b64encode(data).decode(), "mode": files[rel]["mode"],
                        "was": files[rel]["sha"]}
                  for rel, data in sending.items()},
        "archive": time.strftime("%Y%m%d")})
    lifted = []
    for rel in done.get("copied") or []:
        if rel not in sending:
            continue
        files[rel] = dict(files[rel], sha=hashlib.sha256(sending[rel]).hexdigest(), mtime=source["at"])
        write_by_rename(source_file(rel), sending[rel])
        lifted.append(rel)
    return lifted
