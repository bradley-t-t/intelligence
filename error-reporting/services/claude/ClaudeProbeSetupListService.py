"""Lists and packs one machine's setup: the files, CLAUDE.md sections and hooks the sync compares."""

import base64
import fnmatch
import hashlib
import json
import os
import time

from ClaudeProbeHookService import hook_entry
from ClaudeProbeMachineService import HOME, read_json

CLAUDE_DIR = os.path.join(HOME, ".claude")
SETUP_DIRS = ("skills", "hooks", "output-styles", "commands", "agents")
# The settings that must read the same on every machine. They are compared, never written.
SHARED_SETTINGS = ("attribution", "includeCoAuthoredBy", "outputStyle", "skillOverrides")
# The desktop app syncs this folder itself. Nothing here lists it or writes under it,
# whatever a skip list says.
APP_SKILLS = "skills/synced/"
# The Mac mini's memory notes, copied to the other machines under this folder so a rule kept in a note
# reaches sessions and routines there. On the Mac mini they are read from the folder the payload names.
NOTES_TOP = "memory-notes"


def skipped(rel, skip):
    return rel.startswith(APP_SKILLS) or any(fnmatch.fnmatchcase(rel, pattern) for pattern in skip)


def inside(rel):
    """Where a setup path lives under ~/.claude, or None for one that would leave it or
    reach the app's folder."""
    parts = rel.split("/")
    if not rel or rel.startswith("/") or "\\" in rel or ":" in rel or ".." in parts or rel.startswith(APP_SKILLS):
        return None
    return os.path.join(CLAUDE_DIR, *parts)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def note_files(notes):
    """The Mac mini's memory notes (the .md files directly in ~/<notes>) as memory-notes/<name> -> info."""
    files, folder = {}, os.path.join(HOME, *notes.split("/"))
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        path = os.path.join(folder, name)
        if name.endswith(".md") and os.path.isfile(path):
            info = os.stat(path)
            files[NOTES_TOP + "/" + name] = {"sha": sha256_file(path), "mtime": info.st_mtime,
                                             "mode": info.st_mode & 0o777}
    return files


def setup_files(skip, notes=None):
    """Each file in SETUP_DIRS not skipped, as path under ~/.claude -> sha256, mtime and mode, and
    the notes: from ~/<notes> on the Mac mini, from ~/.claude/memory-notes on a machine they are copied to."""
    files = note_files(notes) if notes else {}
    for top in SETUP_DIRS + (() if notes else (NOTES_TOP,)):
        for folder, dirs, names in os.walk(os.path.join(CLAUDE_DIR, top)):
            rel_dir = os.path.relpath(folder, CLAUDE_DIR).replace("\\", "/")
            dirs[:] = sorted(d for d in dirs if not skipped(rel_dir + "/" + d + "/", skip))
            for name in sorted(names):
                rel, path = rel_dir + "/" + name, os.path.join(folder, name)
                if skipped(rel, skip) or not os.path.isfile(path):
                    continue
                info = os.stat(path)
                files[rel] = {"sha": sha256_file(path), "mtime": info.st_mtime, "mode": info.st_mode & 0o777}
    return files


def claude_sections(text):
    """CLAUDE.md as (heading, piece) in order, joining back to the file byte for byte. Every "# "
    line at column 0 starts a section, even inside an unclosed ```, so a stray fence hides nothing."""
    pieces, heading, chunk, seen = [], None, [], {}
    for line in text.splitlines(True):
        if line.startswith("# "):
            if chunk:
                pieces.append((heading, "".join(chunk)))
            heading, chunk = line[2:].strip(), []
            seen[heading] = seen.get(heading, 0) + 1
            if seen[heading] > 1:
                heading = "%s (%d)" % (heading, seen[heading])
        chunk.append(line)
    if chunk:
        pieces.append((heading, "".join(chunk)))
    return pieces


def section_core(piece):
    """A section as compared: LF line ends, no trailing blank lines."""
    return piece.replace("\r\n", "\n").rstrip()


def setup_hooks(settings, skip):
    out = []
    for event, groups in (settings.get("hooks") or {}).items():
        for group in groups or []:
            for hook in group.get("hooks") or []:
                entry = hook_entry(event, group.get("matcher"), hook)
                if not skipped(entry["name"], skip):
                    out.append(entry)
    return out


def mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def setup_list(skip, notes=None):
    path = os.path.join(CLAUDE_DIR, "CLAUDE.md")
    sections = {}
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as handle:
            text = handle.read()
    except OSError:
        text = ""
    for heading, piece in claude_sections(text):
        if heading is not None:
            core = section_core(piece)
            sections[heading] = {"sha": hashlib.sha256(core.encode("utf-8")).hexdigest(), "text": core}
    settings_path = os.path.join(CLAUDE_DIR, "settings.json")
    settings = read_json(settings_path, {}) or {}
    return {"at": time.time(), "files": setup_files(skip, notes),
            "sections": sections, "hooks": setup_hooks(settings, skip),
            "shared_settings": {key: settings.get(key) for key in SHARED_SETTINGS},
            # Every hook in settings.json, skip list or no, so a check that has to see one the sync
            # never compares (the PC's finish-loop entries, wrapped for Git Bash) reads these.
            "hook_names": [entry["name"] for entry in setup_hooks(settings, [])], "claude_md": text,
            "settings_rest": hashlib.sha256(json.dumps({k: v for k, v in settings.items() if k != "hooks"},
                                                       sort_keys=True).encode("utf-8")).hexdigest(),
            "mtimes": {"CLAUDE.md": mtime(path), "settings.json": mtime(settings_path)}}


def setup_pack(paths, notes=None):
    out = {}
    for rel in paths:
        path = inside(rel)
        if notes and rel.startswith(NOTES_TOP + "/") and "/" not in rel[len(NOTES_TOP) + 1:]:
            path = os.path.join(HOME, *notes.split("/"), rel[len(NOTES_TOP) + 1:])
        if path and os.path.isfile(path):
            with open(path, "rb") as handle:
                out[rel] = base64.b64encode(handle.read()).decode()
    return out
