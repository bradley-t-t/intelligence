#!/usr/bin/env python3
"""Draws every system in systems.json, builds the Systems Index page and counts what is out of date.

  SystemDrawingService.py build            write drawings/<slug>.svg, drawings/overview.svg and drawings/prior/<slug>-<date>.svg
  SystemDrawingService.py chat <name>      print one stored chart (a slug, overview, or a prior's file name) exactly as its file
                                           holds it; exit 1 when the file is not what systems.json gives, and print what `main`
                                           holds when this checkout has fallen behind it
  SystemDrawingService.py png <name>       make the chart `chat` prints a PNG and print its path, for showing in the chat
  SystemDrawingService.py check            print `systems: N undrawn: N undated: N unchecked: N overcap: N unordered: N unworded: N undefined: N crossed: N unlinked: N
                                           unowned: N unpublished: N stale: N untested: N` on one line; exit 1 unless every count but untested is 0
  SystemDrawingService.py door             the counts a pull request must leave at 0, the ones its own change can break, and
                                           `selfchecked` (a chart the change both edits and dates) and `unrecorded` (a system that works
                                           differently with no new prior, or a box reworded in `now` alone), both compared with
                                           SYSTEMS_BASE (default: where the branch left origin/main); stops when SystemsPage.html
                                           and the files in page/ do not match
  SystemDrawingService.py page <out.html>  write the Systems Index page: the directory of systems, and a view each for the overview, the network and every system
  SystemDrawingService.py stamp            record that the page as it builds now is the one published
"""
import pathlib
import sys

import SystemPictureService as pictures
# RoutineResultService.py and systems-judge-run.sh import charts_and_dates from this file.
from SystemChangeService import charts_and_dates  # noqa: F401
from SystemCheckService import check
from SystemPageService import PUBLISHED, page_hash, page_html, page_template
from SystemStoredChartService import build, chart, lay_out_all


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command in ("build", "check", "door", "page", "stamp"):
        lay_out_all()
    if command == "build":
        build()
    elif command == "check":
        sys.exit(check())
    elif command == "door":
        page_template()
        sys.exit(check(at_door=True))
    elif command == "chat" and len(sys.argv) == 3:
        print(chart(sys.argv[2]))
    elif command == "png" and len(sys.argv) == 3:
        print(pictures.picture(chart(sys.argv[2]), sys.argv[2]))
    elif command == "page" and len(sys.argv) == 3:
        pathlib.Path(sys.argv[2]).write_text(page_html())
        print(f"page: {sys.argv[2]}")
    elif command == "stamp":
        PUBLISHED.write_text(page_hash() + "\n")
        print(f"published: {page_hash()[:12]}")
    else:
        sys.exit(__doc__)
