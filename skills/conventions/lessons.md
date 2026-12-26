# conventions lessons

Each is one thing a run showed, what to do about it and the evidence, in as many words as it needs. There is no limit on how many there are or how long one is. Read them all before adding one: when one covers the same thing, add to it, keeping every fact and all the evidence. One leaves when it is no longer true or a rule covers it, never to make room. See step 6 of SKILL.md.

- Two full-repo audits disagreed on what could move and the run stalled (Sunday, 2026-12-02). One plan by one session; a later opinion is answered from decisions.md.
- A fixed wait of 7 to 9 minutes sat idle while workers finished in 1 to 3 (Sunday, 2026-12-02). Wait on the worker's done file only.
- A deploy script that names a file was treated as a reason not to move it (Sunday, 2026-12-02). The script changes in the same commit.
- 472 files moved by one map-driven script that rewrote imports, aliases and written paths, with builds green after each batch (TaylorURL, 2026-12-02). Move by map and tool, not by hand per file.
- The mover missed paths inside test regexes, folder lists and a Python path built from pieces; the reviewer found 8, one of which stopped `npm test` at check 17 (TaylorURL, 2026-12-02). After a move, test every regex and path literal in tests and scripts against the new tree before review.
- A worker's delete-by-pattern script left 10 files that would not parse (TaylorURL, 2026-12-02). Every comment worker proves its files with a strip-comments-and-compare check and eslint before its done file.
- The checker and the landing skill both changed during the run (TaylorURL, 2026-12-02). Re-read SKILL.md and the landing skill before the loop's last round, not only at the start.
- A custom `/ship` could not load beside Claude Code's built-in one, so the branch could not land (TaylorURL, 2026-12-02). Check the landing skill loads in step 1, before any work.
- Workers reported Prettier clean when it was not, and moved files re-wrapped their import lines (a client, taylorurl, baytown, chainwork, 2026-12-03). Run the repo's format check after every move batch and before the done file.
- A repo whose scripts run installed on another machine was landed in 17 tasks, each with its own subset deploy and `deploy.sh diff` proof, with no failed routine run (intelligence, 2026-12-03). Cut such a repo by deploy unit, not by folder.
- A move changed a file-location lookup that would have emptied every credential on the Mac, and broke two `~/bin` symlinks (intelligence, 2026-12-03). Before moving a script, list symlinks and `__file__`-relative lookups that reach it and put the re-link in the landing steps.
- A mover rewrote three root-relative paths as file-relative (resourced-careers, 2026-12-03). After a move, table every path expression in moved scripts and compare its resolved value with main's.
- The checker cannot see a comment block made of adjacent one-line JSX comments (all repos, 2026-12-03). The reviewer counts those as one block against the two-line limit.
- Hand-made cases missed ways the run log could wrongly skip a file; random edit, merge and landing histories compared with a separate model found three more (TaylorURL/.github, 2026-12-23). Prove a change to the run log that way.
- A write was read back to prove it landed, but the record read back had expired, so success was still false; and a yes to a delete prompt removed a value replaced while the question waited (cryptofort, 2026-12-24). A read-back checks everything a later read checks, and a wait on a person is an overlap like any other.
- The Ralph loop's script acts on the folder of the machine the session is on, so it could not drive a worktree on the Pi (cryptofort, 2026-12-24). Run the rounds directly against step 3's end conditions and say so in decisions.md.
- A lander filled the read list from a listing of the repo's files, which logs a file nobody opened as judged (all six repos, 2026-12-24). A path goes in judged.txt only when someone read it; `--log` prints the rest.
- Most first guards for shared state failed review: they covered one writer, or a lock two waiters could both take over (all six repos, 2026-12-24). Prove each with real processes in both orders, a holder killed inside the lock, and an old copy running beside the new one.
- Other sessions landed on four of six repos within the hour, leaving 55 files to read again (2026-12-24). Land each repo the moment it passes, and report the count on the merge commit apart from later work.
