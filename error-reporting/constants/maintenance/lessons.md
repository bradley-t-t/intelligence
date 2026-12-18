# Lessons

At most 20 lines. Each is one thing a run showed, with the evidence. A run never edits this file: it prints a `LESSON:` line, and the nightly review moves that line in here through the repository. A new line past 20 replaces the weakest. A lesson seen twice becomes a rule in daily-maintenance.prompt.md and its line is deleted here.

- The portfolio card markup reads `PageSpeed <m> mobile · <d> desktop`, so a live-page check written as `mobile · (\d+)` captures the desktop figure and every entry falsely reads 100 — anchor on `PageSpeed (\d+) mobile` instead.
- `~/bin` is reinstalled from `bradley-t-t/intelligence` and reverts a hand edit within minutes, so fix a harness in the repo and measure today's run from a dated private copy instead of patching it in place.
- The portfolio figures are client-rendered, so proving a release live means grepping the deployed `/assets/index-*.js` bundle for `mobile:<m>,desktop:<d>`, not the page HTML, where no `PageSpeed` string appears at all.
- This routine edits ~/work/taylorurl-com while it sits on `main`, which SHIP.md refuses outright, so budget a step to move the two files to a branch worktree and restore the shared checkout clean before committing, or the landing stops at its own first gate.
- Six sites per slice resolves 12 pairs in about 190 seconds, so 22 sites finish all 44 pairs in roughly 11 minutes rather than the 45 this prompt budgets for 17 - read the clock rather than the estimate before cutting work.
- love.taylor.website's mobile score is bimodal at exactly 100 or 91 because of an intermittent CLS of 0.196, so it can tip either side of 95 from day to day even on fast runners.
- A fresh branch worktree of taylorurl-com has no node_modules, so symlink the primary checkout's before running write:portfolio-provenance or check:portfolio-scores, which both need prettier and the test runner from it.
