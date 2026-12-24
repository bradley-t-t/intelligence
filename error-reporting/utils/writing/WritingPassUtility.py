"""Helpers for writing-pass.py, which loads this file by path (installed as ~/bin/_lib.py).
Each one is a contract the writing pass and its hooks must answer the same way."""

import contextlib
import copy
import json
import os
import shlex
import subprocess
from pathlib import Path

def _profile():
    """The profile reader, owner_config.py, loaded by path: from beside this file first, then from
    the installed tree."""
    import importlib.util
    for path in (Path(__file__).resolve().parent / "owner_config.py",
                 Path.home() / "bin" / "owner_config.py"):
        if path.is_file():
            spec = importlib.util.spec_from_file_location("owner_config", str(path))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module

    class Absent:
        """No reader anywhere: every setting is unset."""
        @staticmethod
        def get(key, default=None):
            return default

        @staticmethod
        def owners():
            return ()
    return Absent


def setting(key, default=None):
    """One value from the owner's profile by dotted key (see owner_config.py)."""
    return _profile().get(key, default)


def owned_prefixes():
    """Repos under the profile's GitHub owners follow the shared workflow;
    anything else is a cloned third-party repo and is left alone."""
    return _profile().owners()

# A directory with a VENDOR.txt is someone else's code, copied in, so no pass touches its subtree.
VENDOR_MARKER = "VENDOR.txt"


def shell_tokens(command):
    """The command's tokens, tolerating a quote the shell would reject. A stray apostrophe in a commit
    message must not stop the walk, or the guard refuses a landing in a repo it never checked."""
    try:
        return shlex.split(command)
    except ValueError:
        try:
            return [t.strip("\"'") for t in shlex.split(command, posix=False)]
        except ValueError:
            return command.split()


def state_root():
    """Where per-machine tool state lives. A cloud session can't write under ~/.claude, so it keeps
    state elsewhere; INTELLIGENCE_STATE_DIR overrides both."""
    override = os.environ.get("INTELLIGENCE_STATE_DIR")
    if override:
        return Path(override)
    if os.environ.get("CLAUDE_CODE_REMOTE"):
        return Path.home() / ".pass-state"
    return Path.home() / ".local" / "state" / "taylorurl"


def run(args, cwd=None, stdin=None):
    """Returns stdout of a command, or None when it fails."""
    try:
        done = subprocess.run(
            args, cwd=cwd, input=stdin, capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    if done.returncode != 0:
        return None
    return done.stdout


def repo_root(cwd=None):
    out = run(["git", "rev-parse", "--show-toplevel"], cwd=cwd)
    return Path(out.strip()) if out and out.strip() else None


def origin_slug(root):
    """Returns `owner/repo` for the origin remote, or None when there isn't one."""
    out = run(["git", "remote", "get-url", "origin"], cwd=root)
    if not out:
        return None
    url = out.strip().removesuffix(".git")
    for sep in ("github.com/", "github.com:"):
        if sep in url:
            return url.split(sep, 1)[1]
    return None


def is_owned(slug):
    prefixes = owned_prefixes()
    return bool(slug) and bool(prefixes) and slug.startswith(prefixes)


def state_path(state_dir, slug):
    """The ledger file for one repo, under the calling tool's state directory."""
    return Path(state_dir) / (slug.replace("/", "__") + ".json")


def load_state(state_dir, slug, empty):
    """The recorded state for one repo, or a copy of `empty`, so two fallbacks never share one object."""
    try:
        return json.loads(state_path(state_dir, slug).read_text())
    except (OSError, ValueError):
        return copy.deepcopy(empty)


@contextlib.contextmanager
def file_lock(path):
    """Held over the read, the change and the write of one state file, across processes."""
    import fcntl
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(str(path) + ".lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def save_state(state_dir, slug, state):
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_path(state_dir, slug)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, path)


def context(state_dir, empty, cwd=None):
    """Returns (root, slug, state) for an in-scope repo, or None to stand down."""
    root = repo_root(cwd)
    if root is None:
        return None
    slug = origin_slug(root)
    if not is_owned(slug):
        return None
    return root, slug, load_state(state_dir, slug, empty)


def vendored_roots(paths):
    """The directories a VENDOR.txt marks, each standing for its whole subtree."""
    return {Path(p).parent for p in paths if Path(p).name == VENDOR_MARKER}


def is_vendored(path, roots):
    return any(root == path or root in path.parents for root in roots)


def landing(command, base, edit_verbs=False):
    """Returns (verb, directory, arguments) for `git commit`, `gh pr create` (and `gh pr edit` with
    edit_verbs), else None. Follows `cd` and `git -C` so the directory is the one the command lands in."""
    tokens = shell_tokens(command)

    cwd = Path(base)
    for i, token in enumerate(tokens):
        head = Path(token).name
        rest = tokens[i + 1:i + 3]
        if head == "cd" and rest[:1]:
            target = Path(rest[0]).expanduser()
            cwd = target if target.is_absolute() else cwd / target
        elif head == "git":
            # `-C` rebinds the directory for this invocation only, but it is
            # the directory the commit lands in, so it wins for this walk.
            args = tokens[i + 1:]
            at = cwd
            while args[:1] == ["-C"] and len(args) > 1:
                target = Path(args[1]).expanduser()
                at = target if target.is_absolute() else at / target
                args = args[2:]
            if args[:1] == ["commit"]:
                return "commit", at, args
        elif head == "gh" and (rest == ["pr", "create"]
                               or (edit_verbs and rest == ["pr", "edit"])):
            return "pr", cwd, tokens[i + 3:]
    return None


def landing_cwd(command, base, edit_verbs=False):
    """The directory a commit or PR-open in `command` would run in, or None."""
    found = landing(command, base, edit_verbs)
    return found[1] if found else None


def read_transcript(path):
    """The rows of a session transcript, or [] when it cannot be read."""
    try:
        return [json.loads(line) for line in open(path, errors="ignore")
                if line.strip()]
    except Exception:
        return []


def final_reply(rows):
    """The text of the last assistant turn, and whether that turn used tools."""
    text, used_tool = [], False
    for row in reversed(rows):
        if row.get("type") == "user":
            break
        if row.get("type") != "assistant":
            continue
        content = (row.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") == "tool_use":
                used_tool = True
            elif block.get("type") == "text":
                text.append(block.get("text", ""))
    return "\n".join(reversed(text)), used_tool

