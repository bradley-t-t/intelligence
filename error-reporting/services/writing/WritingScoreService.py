"""Scores prose with the vendored detector and says which phrases block, for OwnerWordsService.py."""

import importlib.util
import json
import re
import sys
from pathlib import Path


def _shared():
    """WritingRepoService.py, loaded by path so this runs from any directory: found beside this
    file first, then in ~/bin."""
    here = Path(__file__).resolve().parent / "WritingRepoService.py"
    path = here if here.is_file() else Path.home() / "bin" / "WritingRepoService.py"
    spec = importlib.util.spec_from_file_location("intelligence_tools_lib", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Fail closed: a missing WritingRepoService.py leaves _lib unset, and scan() then refuses rather than passing text unread.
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


# A VENDOR.txt subtree is upstream's copy, which nobody here can rewrite, so it never gates.
def is_candidate(rel, vendored=frozenset()):
    path = Path(rel)
    if EXCLUDED_DIRS.intersection(path.parts):
        return False
    if is_vendored(path, vendored):
        return False
    if path.stem.lower() in EXCLUDED_STEMS or path.name.lower().startswith(EXCLUDED_STEMS):
        return False
    suffix = path.suffix.lower()
    if suffix in TEXT_SUFFIXES or rel.endswith(".prompt.txt"):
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
        print(f"WritingScoreService: {len(tracked)} text files tracked; scoring the first "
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
