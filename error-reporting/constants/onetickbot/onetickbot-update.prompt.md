# OneTickBot update: {{JOB}}

You are in the Pi's checkout of OneTickBot (its origin is `/home/sunday/repos/onetickbot.git`), on a branch the update
routine made off `main`. OneTickBot is RuneLite with a bot framework on top.
OSRS shipped a game update and RuneLite released a client for it; this branch
takes RuneLite's changes between the two releases so OneTickBot can log in on
the new revision. Read the project instructions and `AGENTS.md` at the root
first and follow them.

What went wrong:

{{DETAIL}}

Your job is to make the branch hold upstream RuneLite's change faithfully while
keeping everything OneTickBot added. Upstream's two releases are in this repo as
`refs/upstream/<version>`, so `git diff refs/upstream/<old> refs/upstream/<new> -- <path>`
shows exactly what RuneLite changed in a file.

- Conflict markers: keep both sides' intent. Upstream's change to RuneLite code
  wins; OneTickBot's additions (anything under `plugins/onetickbot`, the
  launcher, the loader, its hooks) stay. A file the fork deleted stays deleted.
- Failed unit tests: rerun only those, with
  `JAVA_HOME=/usr/lib/jvm/java-17-openjdk-arm64 xvfb-run -a ./gradlew --no-daemon -q :client:runUnitTests --tests '<class>'`.
  The routine runs the whole suite after you, which takes up to 40 minutes.
- Build failures: fix the cause in OneTickBot's code, usually an API RuneLite
  renamed, removed or changed. Never stub out or delete OneTickBot features to
  make it compile, and never weaken a check.
- `runelite-client/src/upstreamPlanner` stays byte-identical except what
  `agents/UpstreamPlanner.md` lists.
- Nothing may write to the game's chat box, and nothing may mention Microbot.
- Don't touch the versions in `gradle.properties`; the routine set them.
- Don't commit or push. Edit files only; the routine
  commits, builds and lands the result.
- Build with `JAVA_HOME=/usr/lib/jvm/java-17-openjdk-arm64 ./gradlew --no-daemon -q :client:compileJava :client:checkstyleMain :client:pmdMain`
  and finish only when it passes and `git diff --name-only --diff-filter=U` and
  `git grep -lE '^(<<<<<<<|>>>>>>>) '` print nothing.

End with one line, last: `ROUTINE-STATUS: ok` when it builds clean, or
`ROUTINE-STATUS: attention <what a person has to decide>` when it cannot be
done without one.
