"""Writes one machine's share of the setup sync: files, CLAUDE.md sections, hooks and removals."""

import base64
import hashlib
import os
import time

from ClaudeProbeArchiveService import archive, write_bytes
from ClaudeProbeHookWriteService import change_hooks
from ClaudeProbeMachineService import read_bytes, read_json
from ClaudeProbeSetupListService import (
    CLAUDE_DIR, NOTES_TOP, SETUP_DIRS, claude_sections, inside, section_core)


CHANGED = "it changed here after it was listed, so it waits for the next run"


def splice_sections(text, wanted, shared):
    """CLAUDE.md with each wanted section replaced in place, or added after the last shared one in
    the Mac mini's order. Machine-only pieces stay byte for byte."""
    eol = "\r\n" if "\r\n" in text else "\n"
    pieces = [[heading, piece] for heading, piece in claude_sections(text)]
    for heading, core in wanted.items():
        core = core.replace("\n", eol)
        for piece in pieces:
            if piece[0] == heading:
                kept = piece[1].rstrip()
                piece[1] = core + piece[1][len(kept):]
                break
        else:
            after = [i for i, piece in enumerate(pieces) if piece[0] in shared]
            at = after[-1] + 1 if after else next((i for i, piece in enumerate(pieces) if piece[0] is not None),
                                                   len(pieces))
            if at < len(pieces):
                pieces.insert(at, [heading, core + eol + eol])
            elif after:
                # The last piece is shared, so the blank line between can go at its end.
                last = pieces[-1][1]
                pieces[-1][1] = last + ("" if last.endswith(eol) else eol) + eol
                pieces.append([heading, core + eol])
            else:
                # No heading at all: only text above. A missing final line break there
                # would change a machine-only piece, and the check before the write stops it.
                pieces.append([heading, core + eol])
    return "".join(piece for _, piece in pieces)


def own_pieces(text, shared):
    """The pieces of CLAUDE.md that belong to this machine alone, in order."""
    return [(heading, piece) for heading, piece in claude_sections(text) if heading not in shared]


def setup_apply(payload):
    """Writes one machine's share of the setup sync: files by rename, replaced and removed files to
    the archive, CLAUDE.md only in the named sections, settings.json only in its hooks block."""
    tag = payload.get("archive") or time.strftime("%Y%m%d")
    # "guard" holds the checks that stopped a write; the Pi raises attention for each.
    done = {"copied": [], "removed": [], "sections": [], "hooks_added": [], "hooks_removed": [], "refused": [],
            "guard": []}
    for rel, spec in sorted((payload.get("files") or {}).items()):
        path = inside(rel)
        if path is None:
            done["refused"].append([rel, "not a path under ~/.claude this may write"])
            continue
        # The old file is copied to the archive and stays in place until the new one is
        # renamed over it, so the path never goes missing, even if the run is cut off.
        try:
            exists, held = os.path.isfile(path), read_bytes(path)
            if (hashlib.sha256(held).hexdigest() if exists else None) != spec["was"]:
                done["refused"].append([rel, CHANGED])
                continue
            if exists:
                archive(path, rel, tag, keep=True)
            if not write_bytes(path, base64.b64decode(spec["b64"]), spec.get("mode"), was=held):
                done["refused"].append([rel, CHANGED])
                continue
        except OSError as error:  # a file in use on Windows, for one; the rest still go
            done["refused"].append([rel, "couldn't write it: %s" % error])
            continue
        done["copied"].append(rel)

    wanted = payload.get("sections") or {}
    if wanted:
        path = os.path.join(CLAUDE_DIR, "CLAUDE.md")
        try:
            with open(path, encoding="utf-8", newline="") as handle:
                text = handle.read()
        except FileNotFoundError:
            text = ""
        except (OSError, UnicodeDecodeError) as error:
            text = None
            done["refused"].append(["CLAUDE.md", "couldn't read it as text: %s" % error])
        shared = set(payload.get("shared") or wanted)
        held = {heading: hashlib.sha256(section_core(piece).encode("utf-8")).hexdigest()
                for heading, piece in claude_sections(text or "")}
        for heading in [h for h in wanted if text is not None and held.get(h) != payload["sections_was"][h]]:
            done["refused"].append(["CLAUDE.md#" + heading, CHANGED])
            del wanted[heading]
        new = splice_sections(text, wanted, shared) if text is not None and wanted else None
        if new is not None and own_pieces(new, shared) != own_pieces(text, shared):
            # The new file must hold every one of this machine's own sections, byte for byte
            # and in the same order, or nothing is written.
            done["guard"].append("CLAUDE.md: the new file would change this machine's own sections, so it wasn't written")
            new = None
        if new is not None:
            if os.path.isfile(path):
                archive(path, "CLAUDE.md", tag, keep=True)
            if write_bytes(path, new.encode("utf-8"), was=text.encode("utf-8")):
                done["sections"] = sorted(wanted)
            else:
                done["refused"].append(["CLAUDE.md", "it changed while it was being written, so it waits for the "
                                                     "next run"])

    # Hooks change before any script is archived, so no hook is ever left naming a script
    # that has gone: a missing script exits 2, and Claude Code reads that as "block".
    settings_path = os.path.join(CLAUDE_DIR, "settings.json")
    adds, drops = payload.get("hooks_add") or [], set(payload.get("remove_hooks") or [])
    if adds or drops:
        change_hooks(settings_path, adds, drops, done)

    # A script any remaining hook names stays. If settings.json can't be read, every one stays.
    current = read_json(settings_path, {})
    commands = [hook.get("command", "") + " " + " ".join(hook.get("args") or [])
                for groups in ((current if isinstance(current, dict) else {}).get("hooks") or {}).values()
                for group in groups or [] for hook in group.get("hooks") or []]
    for rel in payload.get("remove_files") or []:
        path = inside(rel)
        if path is None or not os.path.isfile(path):
            continue
        if not isinstance(current, dict) or any(os.path.basename(path) in command for command in commands):
            done["refused"].append([rel, "a hook may still run it, so it stays"])
            continue
        archive(path, rel, tag)
        done["removed"].append(rel)
        folder = os.path.dirname(path)
        while folder != CLAUDE_DIR and os.path.basename(folder) not in SETUP_DIRS + (NOTES_TOP,) \
                and not os.listdir(folder):
            os.rmdir(folder)  # an empty folder left by the move, nothing in it
            folder = os.path.dirname(folder)
    return done
