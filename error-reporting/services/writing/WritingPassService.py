#!/usr/bin/env python3
"""Scores tracked prose for AI writing tells and blocks landing text that has them.

    status      what the current repo scores, and what is blocking
    list        paths with unresolved blocking issues, one per line
    check       score the given paths (or --stdin), exit 1 if any block
    allow       retire one flagged phrase in one file, with a reason
    allows      what has been retired, and why
    guard       PreToolUse(Bash) hook: refuse `git commit` / `gh pr create` while text is flagged
    hook-skill  PostToolUse(Skill) hook: arm the copy gate for the copywriting skill
    hook-edit   PostToolUse(Write|Edit) hook: record a written path while armed
    guard-stop  Stop hook: refuse the ending while recorded copy, or the reply, is flagged

Only phrase categories block; rhythm and punctuation scores are reported and never gate.
"""

import sys
from datetime import datetime, timezone

# Fail closed: a missing module must not crash the hook into silence; main() turns it into a block.
try:
    from WritingScoreService import (_LIB_ERROR, ScannerUnavailable, _lib, blocking_issues, context,
                                     describe, load_state, save_state, scan, state_path, survey)
    from WritingLandingService import cmd_guard
    from WritingCopyGateService import cmd_guard_stop, cmd_hook_edit, cmd_hook_skill
    _UNLOADED = "_lib.py"
except Exception as err:
    _lib = cmd_guard = cmd_guard_stop = cmd_hook_edit = cmd_hook_skill = None
    _LIB_ERROR = err
    _UNLOADED = f"{err.name}.py" if getattr(err, "name", None) else "one of its modules"

# Verbs whose failure is a refusal: a run that could not score holds unchecked text.
# Arming and recording gate nothing and fail quietly.
BLOCKING_VERBS = {"guard", "guard-stop"}


def cmd_status():
    ctx = context()
    if ctx is None:
        print("Not an owned git repo; the writing pass does not apply here.")
        return 0
    root, slug, state = ctx
    rows = survey(root, state)
    if not rows:
        print(f"{slug}: no tracked text files to score.")
        return 0

    flagged = [(r, issues) for r, issues in rows if issues]
    print(f"{slug}: scored {len(rows)} text file(s).")
    for result, issues in sorted(rows, key=lambda row: -row[0].get("score", 0))[:10]:
        mark = "BLOCKED" if issues else "ok"
        print(f"  {mark:8} {result.get('score', 0):>3}  {result['label']}")
    if not flagged:
        print("\nNothing blocking.")
        return 0
    print(f"\n{len(flagged)} file(s) blocking:")
    for result, issues in flagged:
        print(f"  {result['label']}")
        for issue in issues:
            print(f"    {describe(issue)}")
    return 0


def cmd_list():
    ctx = context()
    if ctx is None:
        return 0
    root, _, state = ctx
    for result, issues in survey(root, state):
        if issues:
            print(result["label"])
    return 0


def cmd_check(argv):
    """Scores explicit paths, or --stdin text, and exits non-zero if any block."""
    ctx = context()
    root = ctx[0] if ctx else None
    allows = ctx[2].get("allows", {}) if ctx else {}

    if argv[:1] == ["--stdin"]:
        label = argv[1] if len(argv) > 1 else "input"
        results = scan([], root=root, stdin_label=label, stdin_text=sys.stdin.read())
        # Matches what the guard does with a message: no path to file an allow
        # against, so every allow the repo has recorded applies.
        allows = {label: {key for keys in allows.values() for key in keys}}
    else:
        results = scan(argv, root=root)

    blocked = False
    for result in results:
        if result.get("error"):
            print(f"{result['label']}: {result['error']}", file=sys.stderr)
            continue
        issues = blocking_issues(result, allows.get(result["label"], {}))
        state = "BLOCKED" if issues else "ok"
        print(f"{state:8} {result.get('score', 0):>3}  {result['label']}"
              f"  ({result.get('verdict', 'unscored')})")
        for issue in issues:
            print(f"    {describe(issue)}")
        blocked = blocked or bool(issues)
    return 1 if blocked else 0


def cmd_allow(argv):
    ctx = context()
    if ctx is None:
        print("Not an owned git repo; nothing to record.", file=sys.stderr)
        return 0
    _, slug, _ = ctx
    if len(argv) < 3:
        print("usage: writing-pass.py allow <path> <type> <phrase> --reason \"...\"",
              file=sys.stderr)
        return 1
    if "--reason" not in argv:
        print("An allow needs a reason: why is this phrase right as written?",
              file=sys.stderr)
        return 1
    at = argv.index("--reason")
    head, reason = argv[:at], " ".join(argv[at + 1:]).strip()
    if not reason or len(head) < 3:
        print("usage: writing-pass.py allow <path> <type> <phrase> --reason \"...\"",
              file=sys.stderr)
        return 1

    path, issue_type, phrase = head[0], head[1], " ".join(head[2:])
    key = f"{issue_type}|{phrase.strip().lower()}"
    with _lib.file_lock(state_path(slug)):
        state = load_state(slug)
        entry = state.setdefault("allows", {}).setdefault(path, {})
        entry[key] = {"reason": reason, "at": datetime.now(timezone.utc).isoformat()}
        save_state(slug, state)
    print(f"Allowed {key} in {path}: {reason}")
    return 0


def cmd_allows():
    ctx = context()
    if ctx is None:
        print("Not an owned git repo; the writing pass does not apply here.")
        return 0
    _, slug, state = ctx
    allows = state.get("allows", {})
    if not allows:
        print(f"{slug}: nothing allowed.")
        return 0
    for path in sorted(allows):
        print(path)
        for key, meta in sorted(allows[path].items()):
            print(f"  {key}  — {meta.get('reason', '')}")
    return 0


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "status"
    commands = {
        "status": cmd_status,
        "list": cmd_list,
        "check": lambda: cmd_check(sys.argv[2:]),
        "allow": lambda: cmd_allow(sys.argv[2:]),
        "allows": cmd_allows,
        "guard": cmd_guard,
        "hook-skill": cmd_hook_skill,
        "hook-edit": cmd_hook_edit,
        "guard-stop": cmd_guard_stop,
    }
    if mode not in commands:
        print(__doc__, file=sys.stderr)
        return 1
    if _lib is None:
        # Fail closed, like an unrunnable detector: nothing has been checked.
        print(f"BLOCKED: the writing pass could not run.\n\n"
              f"  {_UNLOADED} could not be loaded: {_LIB_ERROR}\n", file=sys.stderr)
        return 2 if mode in BLOCKING_VERBS else 1
    try:
        return commands[mode]()
    except ScannerUnavailable as err:
        # Under a hook this is a block: an unrunnable detector means the text is unchecked.
        print(f"BLOCKED: the writing pass could not run.\n\n  {err}\n", file=sys.stderr)
        return 2 if mode in BLOCKING_VERBS else 1


if __name__ == "__main__":
    sys.exit(main())
