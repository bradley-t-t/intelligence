"""The My Skills section of CLAUDE.md on each machine: what it should hold, and writing the Mac mini's own."""

import base64
import hashlib

import skill_list

from ClaudeSyncRemoteService import remote
from ClaudeSyncSkipService import matches
from ClaudeSyncSourceService import QUIET_SECONDS, source_file


def with_skills(source, patterns, own):
    """(the listing plus the My Skills section one machine should hold, what is wrong with the Mac mini's skills).
    patterns leaves out the skills that machine doesn't get; own is name -> SKILL.md text of those only it has."""
    skills = {}
    for rel in source.get("files") or {}:
        found = skill_list.SKILL_FILE.match(rel)
        if found and not matches(rel, patterns):
            with open(source_file(rel), encoding="utf-8", errors="replace") as handle:
                skills[found.group(1)] = handle.read()
    wrong = skill_list.section(skills)[1]
    text = skill_list.section(dict(own, **skills))[0]
    out = dict(source)
    out["sections"] = dict(source.get("sections") or {})
    out["sections"][skill_list.HEADING] = {"sha": hashlib.sha256(text.encode("utf-8")).hexdigest(), "text": text}
    return out, wrong


def own_skills(host, source, target):
    """The SKILL.md text of each skill only this machine has, by name."""
    rels = [rel for rel in target.get("files") or {}
            if skill_list.SKILL_FILE.match(rel) and rel not in (source.get("files") or {})]
    packed = remote(host, "setup-pack", payload={"paths": rels}) if rels else {}
    return {skill_list.SKILL_FILE.match(rel).group(1): base64.b64decode(data).decode("utf-8", "replace")
            for rel, data in packed.items()}


def write_mini_skills(host, source, shared, apply_on):
    """Puts the My Skills section in the Mac mini's own CLAUDE.md. Returns (lines to print, attention)."""
    listed, wrong = with_skills(source, [], {})
    section = listed["sections"][skill_list.HEADING]
    was = (source["sections"].get(skill_list.HEADING) or {}).get("sha")
    if was == section["sha"]:
        return [], wrong
    if not apply_on:
        return ["@setup note: the Mac mini's My Skills list is behind its skills"], wrong
    if source["at"] - ((source.get("mtimes") or {}).get("CLAUDE.md") or 0) < QUIET_SECONDS:
        return ["@setup note: the Mac mini's My Skills list waits, because its CLAUDE.md was just changed"], wrong
    done = remote(host, "setup-apply", payload={"sections": {skill_list.HEADING: section["text"]},
                                                "sections_was": {skill_list.HEADING: was},
                                                "shared": sorted(shared | {skill_list.HEADING})})
    if skill_list.HEADING not in done["sections"]:
        why = done["guard"] + ["%s: %s" % (name, said) for name, said in done["refused"]]
        return [], wrong + ["the Mac mini's My Skills list wasn't written: %s" % ("; ".join(why) or "no reason given")]
    return ["@setup Mac mini: wrote its My Skills list"], wrong
