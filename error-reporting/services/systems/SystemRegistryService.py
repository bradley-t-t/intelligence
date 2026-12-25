"""Reads the register of systems with Systemizer, which lays the private folder's copy over it, and adds what only this setup
keeps: how each system's result is looked at."""
import json
import pathlib
import sys

import SystemEngineService as engine

HERE = engine.HERE
REPO = HERE.parents[2]
sys.path[:0] = [str(REPO / "error-reporting" / "constants" / "profiles"), str(REPO / "error-reporting" / "models" / "jobs")]
import ProfileConfig as profile  # noqa: E402

engine.load()

from systemizer.services.registers import SystemRegistryService as register  # noqa: E402
from systemizer.services.registers.SystemRegistryService import read, registry, tracked  # noqa: E402, F401

# The door has already said which folder it reads, and that it leaves the private part out.
if register.home() != HERE:
    register.use(HERE)

RESULTS = "error-reporting/constants/jobs/results.json"
PRIVATE = profile.PRIVATE


def results(private=True):
    """How each system's real result is looked at, by slug, with the private folder's laid over it like the register's."""
    text = (REPO / RESULTS).read_text(encoding="utf-8")
    return json.loads(profile.overlay_text(text, RESULTS) if private else text)["results"]
