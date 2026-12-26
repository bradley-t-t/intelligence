"""Puts a change to Syntax on main with a raised version, and waits until its release can be downloaded."""
import json
import re
import subprocess
import time
from pathlib import Path

from SyntaxProviderReadService import ROOT
from SyntaxProviderTurnService import closed

REPO = ROOT / "repo"
NAME = "bradley-t-t/syntax"
BRANCH = "fix/service-settings"
CONVENTIONS = Path.home() / ".claude/skills/conventions/CheckerRunService.mjs"
CHECKS = 3


def run(*command, timeout=600, check=True):
    done = subprocess.run(command, cwd=REPO, capture_output=True, text=True, timeout=timeout)
    if check and done.returncode:
        raise RuntimeError(f"{' '.join(command[:3])} exited {done.returncode}: {(done.stderr or done.stdout)[-600:]}")
    return done.stdout.strip()


def fresh_checkout():
    if not REPO.exists():
        subprocess.run(["git", "clone", "-q", f"https://github.com/{NAME}.git", str(REPO)], check=True, timeout=600)
    run("git", "fetch", "-q", "origin")
    run("git", "reset", "-q", "--hard")
    run("git", "clean", "-qfdx")
    run("git", "checkout", "-q", "-B", BRANCH, "origin/main")
    return REPO


def refused():
    """Why the change in the checkout may not go out, or None."""
    run("git", "add", "-A")
    changed = run("git", "diff", "--cached", "--name-only").splitlines()
    added = [line[1:] for line in run("git", "diff", "--cached", "-U0").splitlines()
             if line.startswith("+") and not line.startswith("+++")]
    why = closed(changed, added)
    if why:
        return why
    count = run("node", str(CONVENTIONS), ".", "--changed", "origin/main", check=False)
    return None if count.endswith("violations: 0") else f"it breaks the file conventions:\n{count[-1500:]}"


def raise_version():
    path = REPO / "project.yml"
    text = path.read_text()
    version = re.search(r'MARKETING_VERSION: "([\d.]+)"', text).group(1)
    parts = [*map(int, version.split(".")), 0, 0][:3]
    new = f"{parts[0]}.{parts[1]}.{parts[2] + 1}"
    text = text.replace(f'MARKETING_VERSION: "{version}"', f'MARKETING_VERSION: "{new}"')
    text = re.sub(r'(CURRENT_PROJECT_VERSION: ")(\d+)', lambda m: f"{m.group(1)}{int(m.group(2)) + 1}", text)
    path.write_text(text)
    return new


def wait_for_checks(sha, event):
    """Every run on the commit, each watched to its end."""
    for _ in range(48):
        runs = json.loads(run("gh", "run", "list", "--commit", sha, "--event", event, "--json", "databaseId"))
        if len(runs) >= CHECKS:
            break
        time.sleep(5)
    else:
        raise RuntimeError(f"only {len(runs)} of {CHECKS} checks started for {sha[:8]}")
    for each in runs:
        run("gh", "run", "watch", str(each["databaseId"]), "--exit-status", "--interval", "20", timeout=3600)


def land(services):
    version = raise_version()
    named = " and ".join(services) if len(services) < 3 else "the AI services"
    title = f"Match what {named} {'accepts' if len(services) == 1 else 'accept'} now"
    body = ("Why: A service changed what it accepts, and a setting it no longer takes would stop a chat from being answered.\n\n"
            "The settings Syntax offers for a model, and how it sends them, follow what the services document now: "
            f"{', '.join(services)}.\n\nRaises the version to {version}.")
    run("git", "add", "-A")
    run("git", "commit", "-q", "-m", title, "-m", body)
    # The git hook ends the commit with the line that says a system made it, and the pull request carries it too.
    body = run("git", "log", "-1", "--format=%b")
    sha = run("git", "rev-parse", "HEAD")
    run("git", "push", "-q", "--force", "origin", BRANCH)
    if not json.loads(run("gh", "pr", "list", "--head", BRANCH, "--state", "open", "--json", "number")):
        run("gh", "pr", "create", "--base", "main", "--head", BRANCH, "--title", title, "--body", body)
    wait_for_checks(sha, "pull_request")
    run("gh", "pr", "merge", BRANCH, "--squash", "--delete-branch", "--subject", title, "--body", body)
    run("git", "fetch", "-q", "origin")
    merged = run("git", "log", "-1", "--format=%H", f"--grep=^{re.escape(title)}", "origin/main")
    wait_for_checks(merged, "push")
    release = json.loads(run("gh", "release", "view", f"v{version}", "--json", "assets"))
    if not any(asset["name"].endswith(".zip") for asset in release["assets"]):
        raise RuntimeError(f"version {version} was merged and its release holds no app")
    return version
