"""Finds the large folders on this machine that no caps.json row covers."""
import os

from DiskCapMeasureService import HOME, shown, size_of

# Bytes. A home folder no caps.json row covers is raised only at this size (SYSTEMS.md test 6);
# smaller, every scratch folder would be listed. Checkouts and tool caches below are skipped.
UNLISTED_FLOOR = 100 * 1024 ** 2
UNLISTED_DEPTH = 2
UNLISTED_SKIP = {".cache", ".npm", ".nvm", ".gradle", ".cargo", ".rustup", ".pyenv", ".local",
                 ".config", ".m2", ".bun", "go", "snap", "node_modules", "__pycache__",
                 ".venv", "venv", "Downloads", "Desktop"}


def cap_stems(rows):
    """Each row's path as a real folder, with its glob cut off."""
    stems = set()
    for row in rows or []:
        target = os.path.expanduser(str(row.get("path") or ""))
        stem = target.split("*")[0].rstrip("/")
        if stem.startswith(HOME + os.sep):
            stems.add(stem)
    return stems


def declared(path, stems):
    """True when a row names this path, something above it or something inside it."""
    return any(stem == path or stem.startswith(path + os.sep) or path.startswith(stem + os.sep)
               for stem in stems)


def is_checkout(path):
    return os.path.exists(os.path.join(path, ".git"))


def workspace(path):
    """A folder holding a git checkout: a working area, not a system's data. That covers
    ~/work/worktrees, every child a checkout, and a run folder keeping its clone beside its notes."""
    try:
        kids = [os.path.join(path, name) for name in os.listdir(path)]
    except OSError:
        return False
    # A system folder holding a checkout is missed: the price of naming no working copy every hour.
    return any(os.path.isdir(k) and not os.path.islink(k) and is_checkout(k) for k in kids)


def unlisted(rows):
    """(@unlisted lines, how many) for each path under ~ on this machine over UNLISTED_FLOOR that
    no caps.json row declares. Read-only, and it never walks a folder a row already covers."""
    stems = cap_stems(rows)
    found, stack = [], [(HOME, 1)]
    while stack:
        parent, depth = stack.pop()
        try:
            names = sorted(os.listdir(parent))
        except OSError:
            continue
        for name in names:
            path = os.path.join(parent, name)
            if name in UNLISTED_SKIP or os.path.islink(path) or declared(path, stems):
                continue
            if os.path.isdir(path):
                if is_checkout(path):
                    continue
                if depth < UNLISTED_DEPTH:
                    stack.append((path, depth + 1))
                    continue
                if workspace(path) or is_checkout(path):
                    continue
            try:
                size = size_of(path)
            except Exception:
                continue
            if size >= UNLISTED_FLOOR:
                found.append("@unlisted %s %d bytes with no caps.json row" % (shown(path), size))
    return sorted(found), len(found)
