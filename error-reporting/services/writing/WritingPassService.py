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

import importlib.util
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path


def _shared():
    """The shared _lib module, loaded by path: hooks run this from any directory, so it is found
    beside this file first, then in ~/bin."""
    here = Path(__file__).resolve().parent / "_lib.py"
    path = here if here.is_file() else Path.home() / "bin" / "_lib.py"
    spec = importlib.util.spec_from_file_location("intelligence_tools_lib", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Fail closed: a missing _lib.py must not crash the hook into silence; main() turns it into a block.
try:
    _lib = _shared()
    _LIB_ERROR = None
except Exception as err:
    _lib = None
    _LIB_ERROR = err

if _lib is not None:
    _state_root = _lib.state_root
    run = _lib.run
    repo_root = _lib.repo_root
    origin_slug = _lib.origin_slug
    is_owned = _lib.is_owned
    vendored_roots = _lib.vendored_roots
    is_vendored = _lib.is_vendored
    read_transcript = _lib.read_transcript
    final_reply = _lib.final_reply
    STATE_DIR = _state_root() / "writing-pass"
else:
    STATE_DIR = None

# What a repo with no allow ledger on record starts from.
EMPTY_STATE = {"allows": {}}


def _scanner():
    """The vendored detector: the copy beside this file first, then the installed one."""
    beside = Path(__file__).resolve().parent / "ai-writing" / "scan.js"
    if beside.is_file():
        return beside
    return Path.home() / "bin" / "ai-writing" / "scan.js"


SCANNER = _scanner()

# Categories naming a specific phrase in the text. Each one points at something
# that can be rewritten, which is what makes it fair to gate on.
BLOCKING_TYPES = {
    "acknowledgment-loop", "ai-citation-markup", "ai-placeholder", "ai-utm-source",
    "chatbot", "confidence-calibration", "cutoff-disclaimer", "false-concession",
    "filler", "formulaic-opener", "future-narrative", "generic-conclusion",
    "hashtag-stuff", "hedge-stack", "hollow-intensifier", "lets-construction",
    "lingering-attention", "normalization-flag", "novelty-inflation",
    "parenthetical-hedge", "real-actual-inflation", "reasoning-artifact",
    "rhetorical-question", "significance-inflation", "social-cta-closer",
    "speculative-opener", "sycophantic", "template-phrase", "tier1",
    "tier1-clarity", "tier2", "tier3", "tier3-phrase", "tier3-phrase-cluster",
    "transition", "vague-attribution",
}

# Backstop for prose with none of the phrases above. Ordinary documents score 0 to 7 and the engine
# calls 35 the top of "some AI patterns", so 40 fires only on uniformly machine-shaped text.
SCORE_CEILING = 40

TEXT_SUFFIXES = {".adoc", ".markdown", ".md", ".mdx", ".rst"}

# Formats that hold user-facing copy only when the path says so. `.txt` is here, not with the
# documents above, because robots.txt and script trees of .txt read as noise.
COPY_CONFIG_SUFFIXES = {".json", ".properties", ".txt", ".yaml", ".yml"}
COPY_CONFIG_RE = re.compile(
    r"(?:^|[/_.-])(content|copy|i18n|l10n|lang|locale|locales|localisation|"
    r"localization|message|messages|string|strings|text)(?:$|[/_.-])",
    re.IGNORECASE,
)

EXCLUDED_DIRS = {
    ".intelligence", ".next", ".nuxt", ".svelte-kit", ".venv", "__pycache__", "build",
    "coverage", "dist", "node_modules", "out", "target", "vendor",
    # skills/ and checklists/ hold model instructions and references that must name the tells.
    "skills", "checklists",
}

# Text carried in, not written here: licenses, generated lists, and SKILL.md definitions that quote
# the patterns. Nobody here may rewrite them.
EXCLUDED_STEMS = ("license", "copying", "notice", "third-party", "third_party",
                  "code_of_conduct", "code-of-conduct", "skill")

# Each file costs a node process. Truncation is announced, because a partial sweep that reports
# "nothing blocking" would be a false pass.
MAX_SCAN_FILES = 400


def state_path(slug):
    return _lib.state_path(STATE_DIR, slug)


def load_state(slug):
    return _lib.load_state(STATE_DIR, slug, EMPTY_STATE)


def save_state(slug, state):
    _lib.save_state(STATE_DIR, slug, state)


# A VENDOR.md subtree is upstream's copy, which nobody here can rewrite, so it never gates.
def is_candidate(rel, vendored=frozenset()):
    path = Path(rel)
    if EXCLUDED_DIRS.intersection(path.parts):
        return False
    if is_vendored(path, vendored):
        return False
    if path.stem.lower() in EXCLUDED_STEMS or path.name.lower().startswith(EXCLUDED_STEMS):
        return False
    suffix = path.suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return True
    return suffix in COPY_CONFIG_SUFFIXES and bool(COPY_CONFIG_RE.search(rel))


def candidates(root):
    out = run(["git", "ls-files", "-z"], cwd=root)
    if not out:
        return []
    paths = [p for p in out.split("\0") if p]
    vendored = vendored_roots(paths)
    tracked = sorted(
        p for p in paths if is_candidate(p, vendored) and (root / p).is_file()
    )
    if len(tracked) > MAX_SCAN_FILES:
        print(f"writing-pass: {len(tracked)} text files tracked; scoring the first "
              f"{MAX_SCAN_FILES}. The rest went unread.", file=sys.stderr)
    return tracked[:MAX_SCAN_FILES]


class ScannerUnavailable(Exception):
    """The detector could not run, so nothing was checked. Raised instead of returning no findings,
    which would look the same as clean text."""


def scan(paths, root=None, stdin_label=None, stdin_text=None):
    """Runs the detector over paths and optional in-memory text; returns results."""
    if not paths and stdin_label is None:
        return []
    args = ["node", str(SCANNER)]
    if stdin_label is not None:
        args += ["--stdin", stdin_label]
    args += [str(p) for p in paths]
    out = run(args, cwd=root, stdin=stdin_text if stdin_label is not None else None)
    if not out:
        raise ScannerUnavailable(
            f"{SCANNER} produced nothing. Node 18+ must be on PATH and the "
            "vendored detector present."
        )
    try:
        return json.loads(out).get("results", [])
    except ValueError as err:
        raise ScannerUnavailable(f"{SCANNER} returned unreadable output: {err}") from err


def issue_key(issue):
    return f"{issue['type']}|{(issue.get('text') or '').strip().lower()}"


def blocking_issues(result, allowed=()):
    """Issues in `result` that gate, minus anything retired for that file."""
    if result.get("error"):
        return []
    found = [
        issue for issue in result.get("issues", [])
        if issue["type"] in BLOCKING_TYPES and issue_key(issue) not in allowed
    ]
    if not found and result.get("score", 0) > SCORE_CEILING:
        found = [{
            "type": "score",
            "text": f"scores {result['score']} ({result.get('verdict')}) — over the {SCORE_CEILING} ceiling",
            "severity": "high",
            "suggestion": None,
            "line": None,
        }]
    return found


def context(cwd=None):
    """Returns (root, slug, state) for an in-scope repo, or None to stand down."""
    return _lib.context(STATE_DIR, EMPTY_STATE, cwd)


def survey(root, state):
    """Returns [(result, blocking issues)] for every tracked text file."""
    allows = state.get("allows", {})
    results = scan(candidates(root), root=root)
    return [(r, blocking_issues(r, allows.get(r["label"], {}))) for r in results]


def describe(issue):
    where = f":{issue['line']}" if issue.get("line") else ""
    fix = f" -> {issue['suggestion']}" if issue.get("suggestion") else ""
    return f"{issue['type']}{where}  {issue['text']}{fix}"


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
    _, slug, state = ctx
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


# The copywriting gate: the skill's copy can go out in a reply or into a tree nobody here owns, so
# once armed, every written text file is recorded and scored fresh at the stop.

COPY_SKILL = "copywriting"
COPY_OVERRIDE = "INTELLIGENCE_ALLOW_COPY"

# Verbs whose failure is a refusal: a run that could not score holds unchecked text.
# Arming and recording gate nothing and fail quietly.
BLOCKING_VERBS = {"guard", "guard-stop"}
VENDOR_MARKER = getattr(_lib, "VENDOR_MARKER", "VENDOR.md") if _lib else "VENDOR.md"


def hook_payload():
    """The hook event on stdin. An unreadable one is an empty one."""
    try:
        return json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        return {}


def hook_session(payload):
    return str(payload.get("session_id")
               or os.environ.get("CLAUDE_CODE_SESSION_ID") or "")


def copy_marker(session):
    """Where an armed gate lives, or None where it cannot have one."""
    if STATE_DIR is None or not session:
        return None
    return STATE_DIR / ("copy-%s.json" % re.sub(r"[^A-Za-z0-9_-]", "", session))


def copy_load(session):
    marker = copy_marker(session)
    if marker is None or not marker.is_file():
        return None
    try:
        return json.loads(marker.read_text())
    except (OSError, ValueError):
        # A marker that cannot be read is a gate that cannot be answered, so it
        # counts as absent rather than as an unanswerable refusal.
        return None


def copy_save(session, record):
    marker = copy_marker(session)
    if marker is None:
        return
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(record, indent=2, sort_keys=True))


def copy_clear(session):
    marker = copy_marker(session)
    if marker is not None:
        try:
            marker.unlink()
        except OSError:
            pass


def copy_recordable(path):
    """Whether a written path is one the gate scores at the stop."""
    try:
        p = Path(path)
        if not p.is_absolute():
            p = (Path.cwd() / p).resolve()
        if not p.is_file():
            return False
        vendored = {d for d in p.parents if (d / VENDOR_MARKER).is_file()}
        return is_candidate(p, vendored)
    except OSError:
        return False


def cmd_hook_skill():
    """PostToolUse(Skill): arms the gate when the copywriting skill is invoked. It never refuses, and
    a plugin prefix on the skill name arms the same gate."""
    payload = hook_payload()
    skill = str((payload.get("tool_input") or {}).get("skill") or "")
    if not re.fullmatch(r"(?:.*:)?%s" % COPY_SKILL, skill):
        return 0
    session = hook_session(payload)
    record = copy_load(session) or {
        "armed": datetime.now(timezone.utc).isoformat(), "paths": [],
    }
    copy_save(session, record)
    return 0


def cmd_hook_edit():
    """PostToolUse(Write|Edit): records a written path while the gate is armed."""
    payload = hook_payload()
    session = hook_session(payload)
    record = copy_load(session)
    if record is None:
        return 0
    path = str((payload.get("tool_input") or {}).get("file_path") or "")
    if path and copy_recordable(path):
        resolved = str(Path(path).resolve())
        if resolved not in record.get("paths", []):
            record.setdefault("paths", []).append(resolved)
            copy_save(session, record)
    return 0


def copy_reply(payload):
    """The text of the reply the stop is ending, as one scorable body."""
    path = payload.get("transcript_path")
    if not path or not Path(path).exists():
        return ""
    try:
        text, _ = final_reply(read_transcript(path))
        return text or ""
    except Exception:
        return ""


def cmd_guard_stop():
    """Stop: refuses while copy the skill produced still scores blocked. The reply is scored too, since
    copy is often handed back to paste; a reply under the word floor is unscorable and passes."""
    payload = hook_payload()
    session = hook_session(payload)
    record = copy_load(session)
    if record is None:
        return 0
    if os.environ.get(COPY_OVERRIDE) == "1":
        copy_clear(session)
        return 0

    paths = [p for p in record.get("paths", []) if Path(p).is_file()]
    ctx = context()
    root = ctx[0] if ctx else None
    allows = ctx[2].get("allows", {}) if ctx else {}
    every_allow = {key for keys in allows.values() for key in keys}

    flagged = []
    try:
        for result in (scan(paths, root=root) if paths else []):
            if result.get("error"):
                continue
            issues = blocking_issues(result, allows.get(result["label"], {}))
            if issues:
                flagged.append((result["label"], issues))
        reply = copy_reply(payload)
        if reply.strip():
            for result in scan([], root=root, stdin_label="the reply being sent",
                               stdin_text=reply):
                if result.get("error"):
                    continue
                issues = blocking_issues(result, every_allow)
                if issues:
                    flagged.append((result["label"], issues))
    except ScannerUnavailable as err:
        # An unrunnable detector leaves the copy unchecked, so refuse and name the way out.
        print(f"BLOCKED: the copywriting gate could not score the copy it holds.\n\n"
              f"  {err}\n\n"
              f"  {COPY_OVERRIDE}=1 stands the gate down.\n",
              file=sys.stderr)
        return 2

    if not flagged:
        copy_clear(session)
        return 0

    listing = []
    for label, issues in flagged:
        listing.append(f"  {label}")
        listing += [f"    {describe(issue)}" for issue in issues]

    print(
        "BLOCKED: the copy written here still reads as AI writing.\n"
        "\n"
        "The copywriting skill's closing gate is unanswered. Rewrite the phrases\n"
        "below — the avoid-ai-writing standard has the replacements — and the\n"
        "gate opens on the next stop.\n"
        "\n"
        + "\n".join(listing) + "\n"
        "\n"
        "Check your work:\n"
        "\n"
        "  ~/bin/writing-pass.py check <path>\n"
        "\n"
        "A phrase that is right as written is retired once, with the reason:\n"
        "\n"
        "  ~/bin/writing-pass.py allow <path> <type> <phrase> --reason \"...\"\n"
        "\n"
        f"  {COPY_OVERRIDE}=1 stands the gate down.\n",
        file=sys.stderr,
    )
    return 2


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
              f"  _lib.py could not be loaded: {_LIB_ERROR}\n", file=sys.stderr)
        return 2 if mode in BLOCKING_VERBS else 1
    try:
        return commands[mode]()
    except ScannerUnavailable as err:
        # Under a hook this is a block: an unrunnable detector means the text is unchecked.
        print(f"BLOCKED: the writing pass could not run.\n\n  {err}\n", file=sys.stderr)
        return 2 if mode in BLOCKING_VERBS else 1


if __name__ == "__main__":
    sys.exit(main())
