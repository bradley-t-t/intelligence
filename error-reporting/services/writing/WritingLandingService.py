"""The writing pass's PreToolUse(Bash) hook: refuses a commit or a pull request while tracked text, or
the message being written, is flagged."""

import json
import re
import sys
from pathlib import Path

from WritingScoreService import _lib, blocking_issues, context, describe, scan, survey


def _values(tokens, i, short, long_):
    """Returns (value, tokens consumed) for a flag in any of its spellings."""
    token = tokens[i]
    if token in (short, long_):
        return (tokens[i + 1] if i + 1 < len(tokens) else None), 2
    if token.startswith(long_ + "="):
        return token[len(long_) + 1:], 1
    if short and token.startswith(short) and len(token) > len(short):
        return token[len(short):], 1
    return None, 0


def landing(command, base):
    """Returns (cwd, [(label, text)]) for a commit or PR create/edit, else None. The texts are the
    commit message and PR body, read off the command line, the only place they exist."""
    found = _lib.landing(command, base, edit_verbs=True)
    if found is None:
        return None
    verb, at, args = found
    if verb == "commit":
        return at, message_texts(args, at, "-m", "--message", "-F", "--file")
    texts = message_texts(args, at, "-b", "--body", "-F", "--body-file")
    texts += message_texts(args, at, "-t", "--title", None, None)
    return at, texts


def message_texts(args, cwd, short, long_, file_short, file_long):
    """Collects inline and from-file message text out of a command's arguments."""
    texts = []
    i = 0
    while i < len(args):
        value, used = _values(args, i, short, long_)
        # A combined short flag such as `-am` still carries a message argument.
        if not used and short and re.fullmatch(rf"-[a-zA-Z]*{short[1]}", args[i]):
            value, used = (args[i + 1] if i + 1 < len(args) else None), 2
        if used and value:
            texts.append((long_.lstrip("-"), value))
            i += used
            continue
        if file_long:
            value, used = _values(args, i, file_short, file_long)
            if used and value:
                try:
                    texts.append((long_.lstrip("-"),
                                  (Path(cwd) / value).expanduser().read_text()))
                except OSError:
                    pass
                i += used
                continue
        i += 1
    return texts


def cmd_guard():
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    found = landing(command, payload.get("cwd") or Path.cwd())
    if found is None:
        return 0
    cwd, texts = found

    ctx = context(cwd)
    if ctx is None:
        return 0
    root, _, state = ctx

    flagged = [(r["label"], issues) for r, issues in survey(root, state) if issues]

    # Message and title are scored as one body: a subject alone is under the engine's ten-word floor.
    # Every allow in the repo applies, since a message has no path to file one against.
    if texts:
        repo_allows = {
            key for keys in state.get("allows", {}).values() for key in keys
        }
        joined = "\n\n".join(text for _, text in texts)
        for result in scan([], root=root, stdin_label="the message being written",
                           stdin_text=joined):
            issues = blocking_issues(result, repo_allows)
            if issues:
                flagged.append((result["label"], issues))

    if not flagged:
        return 0

    listing = []
    for label, issues in flagged:
        listing.append(f"  {label}")
        listing += [f"    {describe(issue)}" for issue in issues]

    print(
        "BLOCKED: AI writing patterns in text this command would land.\n"
        "\n"
        "Rewrite the phrases below, then retry. The avoid-ai-writing skill has\n"
        "the rules and the replacements; invoke it and apply it to these files.\n"
        "\n"
        + "\n".join(listing) + "\n"
        "\n"
        "Check your work, and see everything the repo scores:\n"
        "\n"
        "  ~/bin/writing-pass.py status\n"
        "  ~/bin/writing-pass.py check <path>\n"
        "\n"
        "A phrase that is right as written — a literal term, a heading, an idiom\n"
        "the author uses — is retired once, with the reason recorded:\n"
        "\n"
        "  ~/bin/writing-pass.py allow <path> <type> <phrase> --reason \"...\"\n",
        file=sys.stderr,
    )
    return 2
