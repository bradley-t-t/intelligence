#!/usr/bin/env python3
"""Each routine's results: how much of its goal was due over the last 24 hours and how much was met.

    routine_result.py results     print {"<routine>": {"met": m, "due": d, "misses": [...]}} as JSON,
                                  or {"<routine>": {"unknown": "<why>"}} for a count that could not be made
    routine_result.py covered     print each routine that has a results count, one a line

The nightly routine review runs this and keeps each night's figures beside the run counts. A trim of a
routine's Claude usage holds only when every night after it shows met equal to due, so a routine that gets
cheaper by doing less of its job has its trim undone, and a routine with no count here cannot be trimmed at
all. A night with any routine short of its goal is raised whether or not a trim is waiting.

Every count reads its evidence from outside the routine's own Claude turn: GitHub, main, the machines, the
routine's deterministic files. None reads what a turn said about itself. A count that cannot read its
evidence raises, and the night is unknown, which a trim waiting on it cannot pass. The review's own turn
may not change this file: the run script puts it back.
"""
import datetime
import json
import sys

from RoutineResultBusinessReportsService import business_reports
from RoutineResultPortfolioSpeedService import portfolio_speed_scores
from RoutineResultErrorMonitorService import error_monitor
from RoutineResultOneTickBotUpdateService import onetickbot_update
from RoutineResultRepoUpkeepService import repo_upkeep
from RoutineResultSystemsDrawingsService import systems_drawings_check

# The counts, by the routine name the run ledger keeps.
COUNTS = {
    "business-reports": business_reports,
    "portfolio-speed-scores": portfolio_speed_scores,
    "error-monitor": error_monitor,
    "onetickbot-update": onetickbot_update,
    "repo-upkeep": repo_upkeep,
    "systems-drawings-check": systems_drawings_check,
}


def results(now=None):
    now = now or datetime.datetime.now().astimezone()
    found = {}
    for name, count in sorted(COUNTS.items()):
        try:
            met, due, misses = count(now)
            if not (isinstance(met, int) and isinstance(due, int) and 0 <= met <= due):
                raise RuntimeError("the count gave met %r of due %r" % (met, due))
            found[name] = {"met": met, "due": due, "misses": [str(m)[:120] for m in misses][:10]}
        except Exception as error:  # noqa: BLE001  one count that fails leaves the others standing
            found[name] = {"unknown": " ".join(str(error).split())[:200] or type(error).__name__}
    return found


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("results", "covered"):
        sys.exit(__doc__)
    if sys.argv[1] == "covered":
        print("\n".join(sorted(COUNTS)))
    else:
        print(json.dumps(results()))
