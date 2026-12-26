"""Reads the files a chart's proof rests on when they are kept where Systemizer cannot look: on the Pi and in the other repositories
on GitHub. Nothing read here is kept: Systemizer stores only fingerprints of the lines."""
import concurrent.futures
import json
import re
import subprocess

import SystemScheduleService as schedule

PI_HELD, MOST_BYTES = "pi:", 4_000_000
# A line such as <owner>/<repo>:<path>, which names a repository with no checkout here.
ON_GITHUB = re.compile(r"([\w.-]+/[\w.-]+):(.+)")
# What an entry may write after a path, such as "(made by a run)".
NOTE = re.compile(r" \(.*\)$")
ASK_SECONDS, AT_ONCE = 60, 8
# Runs on the Pi: paths come in as JSON, and their texts go back the same way. "" is a file that is gone.
READER = """
import json, pathlib, subprocess, sys
def text(path):
    if path.startswith("crontab"):
        return subprocess.run(["crontab", "-l"], capture_output=True, text=True).stdout
    file = pathlib.Path(path).expanduser()
    try:
        return "" if not file.exists() else file.read_text(errors="replace") if file.is_file() and file.stat().st_size <= %d else None
    except OSError:
        return None
print(json.dumps({path: text(path) for path in json.load(sys.stdin)}))
""" % MOST_BYTES


def from_pi(paths):
    """{path: its text}, or nothing when the Pi does not answer."""
    machine = schedule.pi_machine() if paths else None
    if machine is None:
        return {}
    command = [*machine, "python3 -c '" + READER.replace("'", "'\\''") + "'"] if machine else ["python3", "-c", READER]
    try:
        done = subprocess.run(command, input=json.dumps(paths), capture_output=True, text=True, errors="replace", timeout=ASK_SECONDS)
        return json.loads(done.stdout) if done.returncode == 0 else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def from_github(repo, path):
    """A file's text on the main branch of a repository, "" when it is gone from there, or None when GitHub could not be asked."""
    try:
        done = subprocess.run(["gh", "api", f"repos/{repo}/contents/{path}", "-H", "Accept: application/vnd.github.raw"],
                              capture_output=True, text=True, errors="replace", timeout=ASK_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else "" if "HTTP 404" in done.stderr else None


def texts(names):
    """{`files` line: its text} for the ones that can be read, in one call to the Pi and a few at once to GitHub."""
    on_pi = {name: NOTE.sub("", name.removeprefix(PI_HELD)) for name in names if name.startswith(PI_HELD)}
    held = from_pi(sorted(set(on_pi.values())))
    away = {name: found.groups() for name in names for found in [ON_GITHUB.fullmatch(NOTE.sub("", name))] if found and name not in on_pi}
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        asked = dict(zip(away, pool.map(lambda parts: from_github(*parts), away.values())))
    return {**{name: held.get(path) for name, path in on_pi.items()}, **asked}
