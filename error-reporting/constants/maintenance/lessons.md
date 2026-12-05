# Lessons

At most 20 lines. Each is one thing a run showed, with the evidence. A run never edits this file: it prints a `LESSON:` line, and the nightly review moves that line in here through the repository. A new line past 20 replaces the weakest. A lesson seen twice becomes a rule in daily-maintenance.prompt.md and its line is deleted here.

- The portfolio card markup reads `PageSpeed <m> mobile · <d> desktop`, so a live-page check written as `mobile · (\d+)` captures the desktop figure and every entry falsely reads 100 — anchor on `PageSpeed (\d+) mobile` instead.
