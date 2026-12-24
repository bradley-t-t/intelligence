"""Reads the register of systems: systems.json, with the private folder's copy laid over it where this machine has one.

A private system's entry, its charts and its own files sit in the private folder at the paths they would have here, so
nothing about it is in the repository. ProfileConfig.py says where that folder is and how the two are merged."""
import json
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path[:0] = [str(REPO / "error-reporting" / "constants" / "profiles"), str(REPO / "error-reporting" / "services" / "jobs")]
import ProfileConfig as profile  # noqa: E402

DATA = HERE / "systems.json"
REGISTER = str(DATA.relative_to(REPO))
RESULTS = "error-reporting/constants/jobs/results.json"
PRIVATE = profile.PRIVATE


def registry(private=True):
    """The whole register as one object. `private=False` is what the repository alone holds."""
    text = DATA.read_text(encoding="utf-8")
    if not private:
        return json.loads(text)
    whole = json.loads(profile.overlay_text(text, REGISTER))
    # The public list keeps three priors, so a private link can outlive the prior it was laid over: that one has no arrows.
    for system in whole["systems"]:
        if "prior" in system:
            system["prior"] = [p for p in system["prior"] if "edges" in p]
    return whole


def results(private=True):
    """How each system's real result is looked at, by slug, with the private folder's laid over it like the register's."""
    text = (REPO / RESULTS).read_text(encoding="utf-8")
    return json.loads(profile.overlay_text(text, RESULTS) if private else text)["results"]


def tracked():
    """Every file a system may own, by repository path: the checkout's and the private folder's."""
    files = subprocess.run(["git", "-C", str(REPO), "ls-files"], capture_output=True, text=True).stdout.split()
    own = [str(p.relative_to(PRIVATE)) for p in PRIVATE.rglob("*") if p.is_file()] if PRIVATE.is_dir() else []
    return sorted(set(files) | {f for f in own if "/__pycache__/" not in f})


def read(path):
    """A tracked file's text, its private part included."""
    return "".join((root / path).read_text(errors="ignore") for root in (REPO, PRIVATE) if (root / path).is_file())
