#!/usr/bin/env python3
"""Draws, counts and publishes the systems in systems.json with Systemizer, the engine SystemEngineService.py loads.

  SystemDrawingService.py method           print the method every system follows; SYSTEMS.txt adds what this setup needs
  SystemDrawingService.py judge            print the second reader's prompt, with what judge.txt adds for this setup
  SystemDrawingService.py build            write every chart in drawings/, a private system's in the private folder
  SystemDrawingService.py chat <name>      print one stored chart (a slug, overview, or a prior's file name) exactly as its file
                                           holds it; exit 1 when the file is not what systems.json gives, and print what `main`
                                           holds when this checkout has fallen behind it
  SystemDrawingService.py png <name>       make the chart `chat` prints a PNG and print its path, for showing in the chat
  SystemDrawingService.py check            print every count on one line, then each fault; exit 1 unless every count but untested is 0
  SystemDrawingService.py door             the counts a pull request must leave at 0, compared with SYSTEMIZER_BASE (default: where
                                           the branch left main)
  SystemDrawingService.py page <out.html>  write the Systems Index page
  SystemDrawingService.py stamp <file>     record that the page this file holds is the one published
  SystemDrawingService.py pin              move to Systemizer's newest commit; run build, page and check after it
  SystemDrawingService.py hints            list the signs of overlap and waste nobody has answered, and change nothing
  SystemDrawingService.py streamline       print the prompt that settles them, with what streamline.txt adds and what waits; exit 1 when nothing does
  SystemDrawingService.py connector <tool> [json]   run one of Systemizer's tools, such as answer_hint, start_change or add_gate
  SystemDrawingService.py install          write the /systems and /system skills as the pinned commit holds them
"""
import sys

import SystemEngineService as engine

engine.load()

from systemizer.__main__ import main  # noqa: E402
# RoutineResultService.py and systems-judge-run.sh import charts_and_dates from this file.
from systemizer.services.registers.SystemChangeService import charts_and_dates  # noqa: E402, F401

# What this command calls them -> what the engine does.
COMMANDS = {"chat": "svg", **{name: name for name in ("method", "judge", "build", "check", "door", "png", "page", "stamp", "list", "hints", "streamline", "connector")},
            # systems-streamline-run.sh settles the hints here, so no chat session is ever told to.
            "install": "install --no-hook"}

if __name__ == "__main__":
    words = sys.argv[1:]
    if words == ["pin"]:
        engine.pin()
    elif words and words[0] in COMMANDS:
        main([*COMMANDS[words[0]].split(), *words[1:], "--at", str(engine.HERE)])
    else:
        sys.exit(__doc__)
