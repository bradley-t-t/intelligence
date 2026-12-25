#!/usr/bin/env python3
"""Builds the My Skills section of CLAUDE.md from each skill's own description: what it is for, then when to use it.
claude_sync.py writes it to every machine. Args: a skills folder, to print its section."""

import os
import re
import sys

HEADING = "My Skills"
INTRO = ("- The skills I made that are on this machine: what each is for, then when to use it.\n"
         "- The hourly Claude sync writes this section from each skill's own description, so change the description, "
         "never this list.")
SKILL_FILE = re.compile(r"^skills/([^/]+)/SKILL\.md$")
# The two limits keep a long description from filling every session with it.
PURPOSE_CAP = 200
WHEN_CAP = 420
SKILLS_CAP = 30
# The Claude account leaves out a skill whose description is longer than this or holds an angle bracket.
ACCOUNT_CAP = 1024


def description(text):
    """The description in a SKILL.md's frontmatter as one line, whether written plain, quoted or folded."""
    parts = text.replace("\r\n", "\n").split("---\n", 2)
    if len(parts) < 3 or parts[0].strip():
        return ""
    found = re.search(r"(?m)^description:[ \t]*(.*(?:\n[ \t]+.*)*)", parts[1])
    if not found:
        return ""
    value = " ".join(re.sub(r"^[>|][+-]?\s*\n", "", found.group(1)).split())
    if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


def shorten(text, cap):
    """The text cut at the last comma or word that fits the cap."""
    if len(text) <= cap:
        return text
    head = text[:cap]
    cut = head.rfind(", ")
    return head[:cut if cut > cap // 2 else head.rfind(" ")].rstrip(" ,;:")


def purpose_and_when(text):
    """(what the skill is for, when to use it), each empty when the description doesn't say."""
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z\"])", text)
    when = [s for s in sentences if re.match(r"(Use|Trigger|Not for)\b", s)]
    rest = [s for s in sentences if s not in when]
    purpose = re.sub(r"\s*\([^)]*\)", "", rest[0]) if rest else ""
    purpose = re.split(r"\s+[-\u2013\u2014]\s+", purpose)[0]
    return shorten(purpose.rstrip("."), PURPOSE_CAP), shorten(" ".join(when).rstrip("."), WHEN_CAP)


def section(skills):
    """(the section's text, what is wrong with the skills it lists), from name -> SKILL.md text."""
    lines, wrong = [], []
    if len(skills) > SKILLS_CAP:
        wrong.append("%d skills are over the My Skills cap of %d, so the last ones aren't listed: fold or retire some" % (
            len(skills), SKILLS_CAP))
    for name in sorted(skills)[:SKILLS_CAP]:
        said = [part + "." for part in purpose_and_when(description(skills[name])) if part]
        if len(said) < 2:
            wrong.append("the description of the skill %s doesn't say what it is for and when to use it" % name)
        whole = description(skills[name])
        if len(whole) > ACCOUNT_CAP or re.search("[<>]", whole):
            wrong.append("the Claude account leaves out the skill %s until its description has no angle brackets and at most "
                         "%d characters" % (name, ACCOUNT_CAP))
        lines.append("- `/%s`: %s" % (name, " ".join(said) or "Its description is missing."))
    return "# %s\n\n%s\n\n%s" % (HEADING, INTRO, "\n".join(lines)), wrong


def main(argv):
    folder = os.path.expanduser(argv[0] if argv else "~/.claude/skills")
    skills = {}
    for name in os.listdir(folder):
        path = os.path.join(folder, name, "SKILL.md")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                skills[name] = handle.read()
    text, wrong = section(skills)
    print(text)
    for line in wrong:
        print(line, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
