"""What the two steps that publish the skills share: running a command, writing files, and where a skill's file is public."""

import os
import subprocess

REPO = "bradley-t-t/intelligence"


def run(*command, cwd=None, timeout=180):
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if done.returncode:
        raise RuntimeError("%s: %s" % (" ".join(command[:3]), (done.stderr or done.stdout).strip()[-300:]))
    return done.stdout


def write_files(folder, files):
    """Writes path -> (bytes, mode) under folder."""
    for path, (data, mode) in files.items():
        target = os.path.join(folder, path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as handle:
            handle.write(data)
        os.chmod(target, 0o755 if mode and int(mode) & 0o100 else 0o644)


def public_path(rel):
    """Where a skill's file sits in the repository. Only README.md and .agents hold MD files there, so each is plain text."""
    return "." + (rel[:-3] + ".txt" if rel.endswith(".md") else rel)
