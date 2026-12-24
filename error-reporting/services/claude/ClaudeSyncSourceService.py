"""The Pi's copy of the Mac mini's setup: its list, its files and its memory notes."""

import base64
import hashlib
import json
import os

from ClaudeSyncRemoteService import remote
from ClaudeSyncStateService import BASE, load

# The last good copy of the Mac mini's setup: its list and its files. An unreachable Mac mini is
# never a Mac mini that deleted everything.
SOURCE_DIR = os.path.join(BASE, "source")
# The Mac mini copy each machine last agreed on, by hash, so a later difference can be read three ways.
AGREED_DIR = os.path.join(SOURCE_DIR, "agreed")
# The memory notes, relative to the Mac mini's home; copied to ~/.claude/memory-notes/ on the other machines,
# whose CLAUDE.md imports their index. A note gone from the Mac mini is archived there. On the Mac mini
# ~/.claude/memory-notes is a link to this folder, so its CLAUDE.md holds the same section.
MAC_NOTES = ".claude/projects/-Users-trentbtaylor-mini/memory"
NOTES_REL = "memory-notes/"
NOTES_HEADING = "Memory Notes"
NOTES_SECTION = ("# " + NOTES_HEADING + "\n\n"
                 "- The owner's memory notes. The Mac mini keeps them, and the Claude sync copies them every hour to "
                 "~/.claude/memory-notes/ on every other machine. Their rules hold on all of them: read a note before "
                 "work it touches. The index below names each note by its file in that folder.\n"
                 "- Edit them only on the Mac mini (`ssh trenton-mini`, the same folder), never in another machine's "
                 "copy: the next sync brings the change everywhere.\n\n"
                 "@~/.claude/memory-notes/MEMORY.md")
# A Mac mini file changed more recently than this may be mid-edit, so it waits for a later run.
QUIET_SECONDS = 600


def with_notes(source):
    """The Mac mini's listing as the Pi and the PC should match it: plus the section that imports the notes.
    A listing with no notes keeps every copy: a read gone wrong, not a Mac mini that deleted them."""
    out = dict(source)
    out["sections"] = dict(source.get("sections") or {})
    out["sections"][NOTES_HEADING] = {"sha": hashlib.sha256(NOTES_SECTION.encode("utf-8")).hexdigest(),
                                      "text": NOTES_SECTION}
    out["has_notes"] = any(rel.startswith(NOTES_REL) for rel in source.get("files") or {})
    return out


def source_file(rel):
    return os.path.join(SOURCE_DIR, "files", *rel.split("/"))


def write_by_rename(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as handle:
        handle.write(data)
    os.replace(tmp, path)


def refresh_source(host, skip):
    """Lists the Mac mini and refreshes the Pi's copy of its files, in report mode too, so the first
    apply run works even with the Mac mini asleep."""
    listing = remote(host, "setup-list", payload={"skip": skip, "notes": MAC_NOTES})
    for rel in NEVER_COPIED:
        # A refetched cache would only drift here; dropping it also lets the sweep below delete
        # any copy an earlier run left.
        listing["files"].pop(rel, None)
    old = (load(os.path.join(SOURCE_DIR, "manifest.json"), None) or {}).get("files") or {}
    want = sorted(rel for rel, info in listing["files"].items()
                  if (old.get(rel) or {}).get("sha") != info["sha"] or not os.path.isfile(source_file(rel)))
    packed = remote(host, "setup-pack", payload={"paths": want, "notes": MAC_NOTES}, timeout=600) if want else {}
    for rel in want:
        if rel not in packed:  # gone between the list and the pack
            del listing["files"][rel]
            continue
        data = base64.b64decode(packed[rel])
        listing["files"][rel]["sha"] = hashlib.sha256(data).hexdigest()
        write_by_rename(source_file(rel), data)
    for rel in old:
        if rel not in listing["files"] and os.path.isfile(source_file(rel)):
            os.remove(source_file(rel))
    write_by_rename(os.path.join(SOURCE_DIR, "manifest.json"), json.dumps(listing, sort_keys=True).encode())
    return listing


SECTION = "CLAUDE.md#"
# /ship and /systems download SHIP.md or SYSTEMS.md and lessons.md fresh on every run, so those
# are caches, never synced. Each skill's SKILL.md still syncs.
NEVER_COPIED = ("skills/ship/SHIP.md", "skills/ship/lessons.md",
                "skills/systems/SYSTEMS.md", "skills/systems/lessons.md", "skills/systems/method.md")
