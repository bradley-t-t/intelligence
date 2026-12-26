#!/usr/bin/env python3
"""Draws and counts the systems in systems.json with Systemizer, the engine SystemEngineService.py loads.

  SystemDrawingService.py method           print the method every system follows; SYSTEMS.txt adds what this setup needs
  SystemDrawingService.py judge            print the second reader's prompt, with what judge.txt adds for this setup
  SystemDrawingService.py recheck          print the prompt for the few boxes whose proof changed, with what recheck.txt adds; exit 1 when none waits
  SystemDrawingService.py proof [slug]     list what waits for that, or each box and arrow of one chart with the lines that prove it
  SystemDrawingService.py build            write every chart in drawings/, a private system's in the private folder
  SystemDrawingService.py chat <name>      print one stored chart (a slug, overview, or a prior's file name) exactly as its file
                                           holds it; exit 1 when the file is not what systems.json gives, and print what `main`
                                           holds when this checkout has fallen behind it
  SystemDrawingService.py png <name>       make the chart `chat` prints a PNG and print its path, for showing in the chat
  SystemDrawingService.py check            print every count on one line, then each fault; exit 1 unless every count but untested is 0
  SystemDrawingService.py door             the counts a pull request must leave at 0, compared with SYSTEMIZER_BASE (default: where
                                           the branch left main)
  SystemDrawingService.py page <out.html>  write the Systems Index page
  SystemDrawingService.py pin              move to Systemizer's newest commit; run build, page and check after it
  SystemDrawingService.py hints            list the signs of overlap and waste nobody has answered, and change nothing
  SystemDrawingService.py streamline       print the prompt that settles them, with what streamline.txt adds and what waits; exit 1 when nothing does
  SystemDrawingService.py connector <tool> [json]   run one of Systemizer's tools, such as answer_hint, start_change or add_gate
  SystemDrawingService.py install          write the /systems and /system skills as the pinned commit holds them, and on the computer
                                           `defaults` names set the timer that keeps the index published
  SystemDrawingService.py upkeep [name]    run the default systems that are due, or one by name; the timer calls this
  SystemDrawingService.py use              print the prompt that looks into systems with no sign of use; exit 1 when none waits
"""
import shlex
import sys

import SystemEngineService as engine

engine.load(from_main=sys.argv[1:2] == ["upkeep"])

from systemizer.__main__ import main  # noqa: E402

# What this command calls them -> what the engine does.
COMMANDS = {"chat": "svg", **{name: name for name in ("method", "judge", "recheck", "proof", "build", "check", "door", "png", "page", "list", "hints", "streamline", "connector", "upkeep", "use")},
            # Streamlining settles the hints here, so no chat session is ever told to.
            "install": f"install --no-hook --command {shlex.quote(shlex.join([sys.executable, __file__]))}"}

if __name__ == "__main__":
    words = sys.argv[1:]
    if words == ["pin"]:
        engine.pin()
    elif words and words[0] in COMMANDS:
        # Systemizer names the folder itself in what its timer runs.
        at = [] if "--at" in words else ["--at", str(engine.HERE)]
        main([*shlex.split(COMMANDS[words[0]]), *words[1:], *at])
    else:
        sys.exit(__doc__)
