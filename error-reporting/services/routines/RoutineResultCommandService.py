"""Runs the commands a results count reads its evidence with."""
import json
import subprocess

TIMEOUT = 180


def run(*args, cwd=None):
    done = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT, cwd=cwd)
    if done.returncode:
        raise RuntimeError("%s failed: %s" % (" ".join(args[:3]), (done.stderr or done.stdout).strip()[-200:]))
    return done.stdout


def gh_json(*args):
    """GitHub, except that an `issue` call goes to the ticket queue."""
    return json.loads(run("tickets" if args[0] == "issue" else "gh", *args) or "null")
