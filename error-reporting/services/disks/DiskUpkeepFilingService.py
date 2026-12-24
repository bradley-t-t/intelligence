"""Sends filing.py to a Mac or the PC, which files the loose files there."""
import json
import os
import re
import subprocess

from DiskUpkeepMachineService import cycle_start, ssh

BASE = os.path.dirname(os.path.abspath(__file__))
FILING_PATH = os.path.join(BASE, "filing.py")
LAYOUT_PATH = os.path.join(BASE, "layout.json")
FILED = re.compile(r"^@filed (\d+) failed=(\d+) busy=(\d+)$", re.M)


def file_loose(device, entry, now, dry, force):
    """Runs filing.py on a Mac or the PC after 02:00 and after 14:00: loose files go into layout.json's folders under
    one naming style. Returns a line for the log, or None when there is nothing to say."""
    if device["kind"] not in ("mac", "windows") or \
            (not dry and not force and entry.get("filed_at", 0) >= cycle_start(now)):
        return None
    try:
        with open(FILING_PATH, encoding="utf-8") as handle:
            source = handle.read()
        with open(LAYOUT_PATH, encoding="utf-8") as handle:
            layout = json.dumps(json.load(handle))
        source += "\nrun(json.loads(%r), %r)\n" % (layout, dry)
        python = "python" if device["kind"] == "windows" else "python3"
        result = subprocess.run(ssh(device) + [python + " -"], input=source.encode(),
                                capture_output=True, timeout=600)
        out = result.stdout.decode(errors="replace").replace("\r", "")
        counts = FILED.search(out)
        if result.returncode or not counts:
            raise RuntimeError((result.stderr.decode(errors="replace") or "it printed nothing").strip()[-200:])
        filed, failed, _ = map(int, counts.groups())
        if failed:
            raise RuntimeError("; ".join(l[8:] for l in out.splitlines() if l.startswith("@failed "))[:200])
    except Exception as error:
        if not dry:
            entry["unfiled_since"] = entry.get("unfiled_since") or now
        return "%s: loose files not filed (%s)" % (device["name"], str(error)[-200:])
    if not dry:
        entry["filed_at"] = now
        entry.pop("unfiled_since", None)
    moved = [l[6:] for l in out.splitlines() if l.startswith("@file ")]
    return "%s: %s %d loose files%s" % (device["name"], "would file" if dry else "filed", filed,
                                        "".join("\n    " + m for m in moved)) if filed else None
