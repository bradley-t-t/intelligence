"""Repository helpers for WritingScoreService.py, which loads this file by path (installed as
~/bin/WritingRepoService.py)."""

import copy
import json
import os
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
