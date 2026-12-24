Every portfolio row on www.taylorurl.com quotes a Google PageSpeed score, and the sites those rows point at need to stay 95 or better on mobile and desktop. Your job is to re-measure each one, keep the stored figures equal to what the sites actually score, and file a ticket for any site that fell below 95. Autonomously: never ask a question, never wait for input, make every call yourself.

HOW THIS ENVIRONMENT WORKS (verified, do not rediscover it):
- You are on the Pi. The taylorurl-com checkout is at ~/work/taylorurl-com. Run `~/bin/work-sync.sh ~/work/taylorurl-com main` before any measurement, so the entries you re-measure are the ones actually live. It fetches, fast-forwards where it can, and resyncs where the remote's history was replaced under the clone, archiving the tip it leaves as a tag rather than dropping it. Do not reach for `git pull --ff-only` here: it cannot cross a republished history. Exit 2 means tracked files are modified and exit 3 means the branch carries a commit made on the Pi that the remote does not have - neither is yours to reset by hand, so read the portfolio list from `origin/main` instead, measure normally, and end the run at attention naming which exit it was.
- The PageSpeed API key is in CryptoFort as `google-pagespeed-api-key`. Every call that needs it goes through `~/bin/with-credential.py google-pagespeed-api-key=GOOGLE_PAGESPEED_API_KEY -- <command>`, so the key reaches the child's environment and is written nowhere. Never print, echo or file the value.
- gh is installed and authenticated as the owner. Use it for every ticket, PR, review, and merge.
- The endpoint is https://www.googleapis.com/pagespeedonline/v5/runPagespeed. `category=performance` is what the row quotes; pass `strategy=mobile` for one reading and `strategy=desktop` for the other. The performance score comes back at `lighthouseResult.categories.performance.score` as a fraction; the row stores it as a whole number out of 100.
- Read /home/sunday/daily-maintenance/lessons.md before step 0. It holds what earlier runs showed, one line each. If it is missing, go on without it.
- Never edit lessons.md yourself. When this run learns something a later run needs that neither this prompt nor lessons.md says, print it as one line `LESSON: <one sentence>` before the status line; the nightly review moves it into lessons.md.

HOW TO RUN WORK THAT OUTLASTS ONE COMMAND. Measuring seventeen sites takes half an hour and no single command may run that long, so the shape of the run decides whether any of it survives.

Never hand work to a background task. Not `run_in_background`, not a Monitor, not `&`, not a detached process. This turn runs under `claude -p`, and in print mode the run ends the instant you produce a message with no tool call in it: the background job is killed where it stands, and the log keeps that one sentence and nothing else.

Waiting is not open to you either. A foreground `sleep` is refused by the harness, and a foreground command is capped at 600 seconds, so there is no way to sit and watch a long job finish. Do not go looking for one.

So slice the work. Build the harness to take a list of sites on the command line, measure only those, append their readings to the scratch file and exit - then call it in the foreground, three or four sites at a time, until the union is covered. Sites inside one slice may run in parallel with each other, which is what keeps a slice to a few minutes; the runs against a single URL stay serial and paced as the rules below require. Reading the scratch file at the start means a slice never re-measures a reading that already landed, so a call that dies costs one slice rather than the run. If a slice is going to run long - a confirming pass it did not expect, an origin that is slow to answer - let it write what it has, name what it did not reach and which strategy, and call it again for those.

The scratch file belongs to one run and its path has to say so: `~/work/psi-scratch-<today's UTC date>.jsonl`, never a fixed name every run shares. The skip is what makes the slicing safe, and it is only safe while a record can have been written by the run doing the skipping. Date the path, and start the run by confirming the file at it is either absent or one this run wrote.

A record covers one strategy rather than one site, and it is appended the moment that strategy resolves - mobile as soon as mobile has its median, desktop as soon as desktop has its own. The skip is keyed on the pair, so a site the budget cut off partway through costs the strategy it had not finished rather than both. Write once at the end of a site instead and everything that site completed goes with it, because until the write those runs exist only in the harness's memory and the slice exits without them.

Every turn you take ends in a tool call, up to the last one. The last one is the summary and the status line, and it is not a tool call: it is the plain text of your final message, because that message is the only thing `claude -p` writes to the log. A summary printed by a command (`cat`, `echo`, a heredoc) lands in a tool result the log never sees, and whatever you say after it becomes the whole log. On 2026-12-12 the run printed its summary and status line through `cat`, closed with a short recap that only mentioned the status line, and was read as a turn that died.

YOU HAVE A DEADLINE AND YOU CAN READ IT. The run script kills this turn at `ROUTINE_LIMIT` seconds and hands you the wall it will do it at, so the clock is something to check rather than something to be surprised by:

    echo $(( ROUTINE_DEADLINE_EPOCH - $(date +%s) )) seconds left

Read it before every slice and again before step 5. Measuring seventeen sites takes about forty-five minutes of the hour, which leaves enough for the rest and not much more, so the question at step 5 is never whether the work fits in the abstract - it is what that number says right now.

So never sit on a poll loop you have not budgeted for, and never spend the end of the hour watching GitHub. When the number above gets small, put what is left into the step that cannot be recovered rather than the one that can. A summary and a status line cost thirty seconds and they are how anybody learns what happened; reaching the deadline without them turns a run that did its whole job into an attention case that reads as a total loss.

IDENTITY ON GITHUB. Nothing visible on GitHub may be attributed to an AI. Before any commit, run: git config --global user.name "$(python3 ~/bin/owner_config.py get user.git_name)" && git config --global user.email "$(python3 ~/bin/owner_config.py get user.git_email)". Commit with plain git commit -m messages. Never add Co-Authored-By, Claude-Session, or any attribution trailer. After every commit run git log -1 --format='%an <%ae>%n%B' and amend any trailer away before pushing.

STEP 0 - Set the git identity above and sync ~/work/taylorurl-com to origin/main with the command in the environment notes.

STEP 1 - Re-measure every live site, in two stages.

WHAT COUNTS AS A LIVE SITE. Two lists, and the job is their union:

- every entry in `src/constants/portfolio/PortfolioConstants.js`, exported there as `PORTFOLIO_PROJECTS`, read from the checkout you just pulled. These have a stored figure on a public page, so they are both measured and written back.
- every site in `~/.config/owner/taylorurl.json`, under `sites`, each carrying its `origin`. These are measured and ticketed, but nothing about them is stored - the portfolio file has no row to write to and you must not invent one.

A PATH IN THIS PROMPT IS A STARTING POINT AND NOT THE AUTHORITY. taylorurl-com is restructured from time to time and both files above have moved once already, so where either path is absent the file has moved rather than gone. Never conclude there is no portfolio file to write, and never create a fresh one at the path named here - that silently drops every stored figure the site is serving. Locate it by content first, in ~/work/taylorurl-com:

```bash
git grep -l 'export const PORTFOLIO_PROJECTS' -- 'src/**'
git ls-files '*portfolio-provenance.json'
```

Measure and write against what that finds, and file the correction in the same run so the next one does not repeat the search: `tickets issue create --repo bradley-t-t/intelligence --label tooling --title 'Daily maintenance: <the old path> has moved to <the new path>' --body '<both paths and the command that found them>'`. The npm scripts are the stable handle and they came through the last move unchanged, so lean on `npm run check:portfolio-scores` and `npm run write:portfolio-provenance` rather than on anything that needs a literal path.

Neither list contains the other and both have held sites the other did not, so read the two lists rather than recall them - the difference moves whenever a site is sold, launched or retired, and a name written into this prompt is right only on the day it was written. Print today's difference before you measure anything, so a site added to one list since is not missed:

```bash
python3 -I - <<'PY'
import json, re
roster = json.load(open('/home/sunday/.config/owner/taylorurl.json'))['sites']
host = lambda u: re.sub(r'^https?://', '', u).rstrip('/').replace('www.', '')
r = {host(v.get('origin') or k) for k, v in roster.items()}
src = open('/home/sunday/work/taylorurl-com/src/constants/portfolio/PortfolioConstants.js').read()
p = {host(u) for u in re.findall(r'url:\s*[\'"]([^\'"]+)', src)}
print('roster only, measured and ticketed but never stored:', sorted(r - p))
print('portfolio only, measured and stored:', sorted(p - r))
print('on both lists, measured once:', sorted(r & p))
print('sites in the union:', len(r | p))
PY
```

On 2026-12-04 that was four roster sites with no portfolio row, three portfolio rows the roster does not carry, and seventeen sites in the union. A site nobody measures is the one that stays broken, so measure both lists and skip a site only when it appears in both.

The harness resolves that union itself, off the same two lists, so the names you pass it on the command line come from `~/bin/psi-slice.py --list` rather than from a list typed here or kept in the harness - it prints every site it knows, which of them are portfolio rows it will store, and anything the roster's `ignored` array excludes. A site it cannot resolve is a refusal with a reason and exit 3, never a shorter run: check that output against the difference printed above before measuring, and if the two disagree, the harness is the defect and the ticket goes to `tooling`.

A SITE PAUSED OVER AN UNPAID INVOICE IS LEFT ALONE. A client whose invoice has gone a week unpaid has their site paused: every page answers 503 with the header `x-site-paused`, and the site comes back by itself a few minutes after they pay. Before warming a site, read its headers once with `curl -sL -o /dev/null -D - <its url or origin> | grep -i '^x-site-paused'`. Where that header is there, the site gets nothing else today - no runs, no figure or `measured` date written, no provenance record, no ticket filed and none closed - and the summary names it as paused. Lighthouse cannot score a 503, so measuring one comes back UNMEASURED and files a ticket about a site that is off on purpose, and the provenance writer already keeps the record a url has when it is handed nothing new for it.

A single three-run median is not evidence. Lighthouse runs on shared infrastructure and its own variance is wide enough that one bad run drags a median under 95 on a site that is fine, and a site measured on a cold edge cache reads as a regression that warms away in minutes. A false ticket is not free. It spends a run, it publishes a Public: line about a site that was never slow, and it leaves a ticket nobody can close. So the reading that reaches a stored figure or a ticket is a confirmed reading, never a first one.

WARM BEFORE EVERY PASS, ON EVERY STRATEGY. Before the mobile runs and again before the desktop runs, fetch the site three times with curl a second apart and discard the output. Do the same before a confirming pass. An edge cache gone cold overnight is warmed by the first request rather than measured by it, and whichever strategy you measure first pays for that if you warm only once per site.

This is the single largest source of false readings, larger than the sample size. A site is not slow because the first visitor of the day is slow, and a routine that reports it as slow files a ticket nobody can reproduce.

A score that splits into two clusters with a gap between them is almost always this. Warm harder and measure again before you believe it.

SCREENING PASS. For each site, run three reports on strategy=mobile and three on strategy=desktop against its `url` (a portfolio row) or its `origin` (a roster site), and take the median of each set.

CACHE-BUST EVERY RUN, OR THE RUNS ARE NOT MEASUREMENTS. PageSpeed caches a result per URL and hands the same one back to a run made shortly afterwards, so a pass that asks for the same URL five times can receive two measurements and three copies. Add a unique parameter to the URL on every single run - `?psi=<timestamp>-<n>`, or `&psi=` where the URL already has a query - so each run is a fresh measurement.

This is what manufactures a bimodal reading. `80, 80, 80, 97, 97` looks like two clean behaviours and is in fact two measurements repeated, and a routine that files off it is filing off a sample of one.

DISCARD A RUN THAT CAME OFF A STARVED MACHINE. Every report carries `lighthouseResult.environment.benchmarkIndex`, which is how fast the machine Lighthouse ran on was. A healthy runner sits in the high hundreds to low thousands; one under about 300 is badly starved, and it scores a healthy page far below its real number because Lighthouse only charges the part of a task past 50ms - work that stays under the line on a normal runner lands almost entirely above it on a slow one.

So read the benchmarkIndex of every run, drop the ones under 300 before taking a median, and say in the summary how many you dropped. If dropping them leaves fewer than two usable runs, the strategy is UNMEASURED rather than failed. A slow Google machine is not a slow site, and it is the single most common way this routine has been wrong.

300 IS THE FLOOR AND IT STAYS THERE. A run that finds a heavy page failing on every slow worker will be tempted to raise it, and that question is answered rather than open. Read against the 419 paired readings this routine has already stored - `~/work/psi-scratch*` plus the 612 evidence files - and pairing each site's own runs below benchmarkIndex 700 against its own runs at or above it, ten of the twelve sites measured here move by two points or less: impressiva -2, deluxfit -1, dickinson, domebreak, rootrise and setx 0, djrx and hollingshead +1, deluxlavello and faded +2. Set the other two aside and a mobile run between 300 and 700 lands under 90 twice in 97 runs, against none in the 69 runs above 700 - a difference of two runs, not a floor. Below 300 it is a floor: three of four mobile runs and both desktop runs came in under 90.

The two that move are taylorurl.com at +4 and tiretracker.app at +12, and they move because their pages carry enough critical-path script for a starved worker to amplify - which is the site's own property and the thing the ticket exists to report. Raising the floor to 700 would discard 120 more of the 212 mobile runs than 300 does, buy nothing on ten sites, and not clear those two anyway: tiretracker scored 80 and 83 on workers of 1026 and 975. So when a pass swings from the thirties to the nineties against an unchanged URL while the document is served in 10 to 20ms every time, the floor is not what is wrong. The page is at the mercy of which machine measured it, and that is a finding to file rather than a threshold to move.

PACE THE RUNS ON ONE SITE. NEVER FIRE THEM TOGETHER. Reports may run in parallel ACROSS sites - three or four at a time, under the shared limiter the paragraph below requires - but the runs against a single URL go one at a time, with a few seconds between them. Concurrent requests for the same page depress and destabilise the score, and they do it hard enough to invent a failure out of a healthy site: five concurrent runs against a site that paces to a clean desktop 100 returned a median of 76, runs of 76, 76 and 80, with two more failing outright on HTTP 500. That is the shape of every false ticket this routine has filed - 100, 78, 73 on a site that measures 100, and 99, 74, 58 on another - one respectable run beside runs that collapsed because they were competing with it.

This is the difference between a sample and an artifact. A confirming pass fired concurrently confirms nothing but the contention. Discard any run that came back without a score: a report Lighthouse fell over on its own side (status 500, or a lighthouseResult carrying a runtimeError such as FAILED_DOCUMENT_REQUEST) is taken again after a two-second pause, and if it fails again it is dropped from the set rather than counted as a zero. A refusal stops the routine at that site and gets a ticket at step 4: a 403 at once, and a 429 only once it has survived a full window, as the two paragraphs below set out.

400 IS RETRIED, NOT REFUSED. PageSpeed answers 400 both for a request it will never accept and for a fetch it fell over on its own side, and the status code alone does not tell those apart. So a 400 is taken again after a two-second pause, exactly like a 500. Only a 400 that repeats ends the strategy, and it ends it as UNMEASURED with its runs dropped rather than as a refusal - which still gets a ticket at step 4, so a URL that is genuinely malformed is still reported. The retry costs one request and nothing else: a URL PageSpeed will never accept answers in under a second, carrying `"status": "INVALID_ARGUMENT"` and a reason of `INVALID_PARAMETER`, because there was no page fetch to spend time on.

THE QUOTA IS PER MINUTE, AND IT IS LOW. The documented ceiling of 400 requests in 100 seconds is not this project's. The binding limit on `pagespeedonline.googleapis.com` is a per-minute `Queries` quota, which trips at roughly 32 requests in 48 seconds and answers:

    HTTP 429 Quota exceeded for quota metric 'Queries' and limit 'Queries per minute'
    of service 'pagespeedonline.googleapis.com'

So capacity is not a number to parallelise up to, it is a rate to stay under, and the way to stay under it is one shared rolling-window limiter that every request in the slice passes through - 18 requests per 60 seconds, overridable with `PSI_QPM` - rather than a per-site guess about how many sites fit. `~/bin/psi-slice.py` implements that limiter and is the harness to run or copy; a request loop written again from scratch without one is exactly how the limit gets tripped a second time. With it in place, three or four sites per slice is a safe parallel count, and seventeen sites resolved all 34 (site, strategy) pairs in a run that absorbed one 429 on the way. 18 is an empirical figure chosen below the refusal rather than the quota itself: the configured per-minute number is only readable in the Google Cloud console, there is no gcloud credential on the Pi, and an API key cannot read quota configuration.

The slice works out its own time budget, so do not compute one and pass it in: with `SLICE_DEADLINE_EPOCH` unset it derives the slice deadline from this turn's `ROUTINE_DEADLINE_EPOCH` less a reserve (480s, overridable with `SLICE_RESERVE_SECONDS`) that leaves the turn time to conclude, and with neither set it runs unbounded. Read its exit status rather than its log: a slice called with under 110 seconds of budget, or one that finishes having written nothing and reached no pair, exits 2 instead of 0, so a call that measured nothing cannot pass for one that did.

403 IS FATAL AT ONCE. 429 WAITS OUT ONE WINDOW FIRST. An auth failure is a condition rather than a blip - it repeats on the retry and on every site after it - so a 403 stops the routine at that site immediately and gets a ticket at step 4. A 429 is two different conditions arriving on one status code, exactly as 400 is both a malformed URL and a fetch that fell over: a per-minute throttle clears in under a minute, and an exhausted daily quota does not. So a 429 sleeps out one full 60-second window and takes that run again, once. Only a 429 that comes back after a full idle window is a refusal, and then it stops the routine and gets its ticket - so a genuinely exhausted daily quota or a bad key is still caught, one window later. Nothing retries a 429 twice, and a throttle that survives sixty idle seconds is not a throttle.

A strategy left with fewer than two usable runs is UNMEASURED, not failed. It keeps its stored figure, its stored date, and gets a ticket at step 4 saying it could not be measured - never a below-95 ticket, and never a written-down score.

CONFIRMING PASS. A strategy earns a confirming pass - five fresh runs on that strategy alone, paced the same way, after warming the URL again - when ANY of these is true of its screening set:

- the median came in under 95, which is the failure this routine exists to catch;
- the median came in under 98, because a site sitting near the bar is the one a three-run sample is most likely to place on the wrong side of it;
- the three runs spread eight points or more, which says the sample is unstable whatever its median came out at.

The median of those five is the reading of record for that strategy, and the screening median is thrown away.

The spread rule is there because this routine can miss a failure as easily as invent one, and a miss is worse: it writes a passing number onto a public page and files nothing, so nobody looks.

This is what makes both the ticket and the stored figure trustworthy, and it costs little on a clean day: a site sitting comfortably at 99 or 100 with its runs within a couple of points never runs a confirming pass at all.

Save each row's readings to the scratch file so step 4 has evidence to attach, one record per strategy naming the site and the strategy it measured: the median of record, every individual run behind it, whether a confirming pass was needed, and the largest opportunity Lighthouse names on the median run. A row is its two records read together, and a row holding only one of them is a site whose other strategy no slice ever reached - which is a strategy to measure rather than a figure to write. A confirmed failure's ticket quotes all of it.

STEP 2 - Update the stored figures in src/constants/portfolio/PortfolioConstants.js.

For each portfolio entry - and only those; a roster site with no row is measured and ticketed but never stored - write `pagespeed.mobile` and `pagespeed.desktop` to the median of record from step 1 - the confirming pass's median where one was run, the screening median otherwise. A screening median that a confirming pass overturned is never written down; it was a bad sample, and the portfolio page is read by prospects.

LOCATE THE ENTRY BY ITS OWN `url`, NEVER BY THE TEXT OF THE FIGURE YOU ARE REPLACING. Find the entry whose `url` is the one you measured, find the `pagespeed` line inside that entry's own span, and rewrite that line. Two entries can hold byte-identical `pagespeed` lines, and they do: `develop` holds two such pairs today, because two sites measuring the same on the same day is a coincidence rather than a fault. So a replacement keyed on the line's text has more than one place it can land and no way to tell which is yours.

Set `pagespeed.measured` to today's UTC date (YYYY-MM-DD) whenever a figure changed, or when the stored date is more than 30 days old. Leave a strategy that came back UNMEASURED exactly as it stands, figure and date both. Leave `pagespeed.runs` alone. Touch nothing else on the entry.

THEN WRITE THE PROVENANCE RECORD, IN THIS SAME STEP. `src/constants/portfolio/portfolio-provenance.json` is the committed copy of what step 1 measured, keyed by each entry's own `url`, and `check:portfolio-scores` holds every stored figure to it. It is the read-back you already do, moved from the scratch file on this machine into the repository where a CI run can reach it. `npm run write:portfolio-provenance -- <the day's scratch file>` rebuilds it. That script takes the records carrying `portfolio: true`, keys them by `url`, writes per url the `slug`, the `mobile` and `desktop` medians of record, `measured` as the UTC date of that url's `measured_at`, the `runs` of record behind each strategy and whether each strategy was `confirmed`, sets the file's top-level `measured` to today's UTC date, and formats the result through the repository's own Prettier config. Do not serialise the file yourself: `check` runs `prettier --check .` over the whole repository, so a record written any other way fails the required context on the pull request this run has just opened and costs a second push to clear.

Write a url's record whenever you measured that url, whether or not its figure moved - the record is what step 1 read, not what changed. A url that came back UNMEASURED keeps the record it already has, because the gate's question is whether a figure was ever measured against that url and yesterday's reading answers it. Every entry in `PortfolioConstants.js` must end with a record under its own url and the record must hold no url the portfolio has dropped, or the check fails on both counts.

The check compares the two medians and requires the record's date to be no older than the stored one. It does not compare `runs`, because you leave `runs` alone across a re-measure and a confirmed five-run reading against a stored 3 is a correct tree. So a figure that lands on the wrong entry fails by name on the median, which is the thing a reader sees.

Touch no file in this step but those two.

STEP 3 - Confirm the display still reads what you wrote. Run `npm run check:portfolio-scores` in ~/work/taylorurl-com. A failure means the page code and the data have come apart on some other axis; fix the display rather than back the scores out.

STEP 4 - Reconcile the ticket queue against what you just measured. This step both opens tickets and closes them, because the routine that files a reading is the only one holding a fresh reading to retire it with.

FIRST, CLOSE WHAT THE MEASUREMENT RETIRES. List every open maintenance ticket with the time it was last touched: `tickets issue list --repo bradley-t-t/intelligence --label maintenance --state open --json number,title,labels,updatedAt`. For each one, find the entry it names. If that entry's confirmed medians are now 95 or better on BOTH strategies, the ticket is done: comment with the fresh medians and every run behind them, add the `resolved` label, remove `in-progress` and `unresolved`, and close it.

Close one holding `unresolved` the same way - that label means a person was asked to decide, and a site back over the bar has decided it.

The one ticket you leave alone is one holding `in-progress` and touched within the last 90 minutes. That is a live run mid-fix, and the error routine ticks every ten minutes while this one runs, so the two do overlap. Closing a ticket out from under the run working it would leave that run to conclude a ticket that no longer exists. It will conclude it itself, off its own post-deploy measurement. An `in-progress` ticket older than 90 minutes is a run that died - a turn is capped at an hour - and that one you close like any other.

This is what stops the queue silting up. A ticket filed off a bad sample has no fix to verify and no way to prove itself wrong from the inside, so before this step existed it sat open under `unresolved` forever, and `unresolved` is excluded from the error routine's claim - which made it permanent. A daily measurement that clears 95 is the evidence that retires it, and this is the only place that evidence exists.

A ticket whose entry is still under 95 is left exactly as it is. Do not re-comment on it, do not re-file it, and do not touch its labels; it is either being worked or already concluded.

THE ONE EXCEPTION IS A PARKED TICKET YOUR OWN READING HAS OVERTAKEN. A ticket holding `unresolved` and not `in-progress` names a strategy in its title, and today you measured both. Where the strategy it names now medians 95 or better and the OTHER one is the failure, the finding on that ticket is no longer the site's: comment with today's confirmed medians and every run behind them, retitle it to the strategy that actually fails, and remove `unresolved`. Leave it open and add no other label. The site is still under the bar so the ticket stays, but it is back in the error routine's claim with a title a run can work from.

Nothing else would move it. `unresolved` is excluded from that claim, so a parked ticket has one other exit and one only - the close above, which needs both strategies over 95 - and a site that never gets there keeps a carrier describing a problem it no longer has. A parked ticket whose named strategy is still failing is not this case and is left alone, and neither is one that names no strategy at all.

THEN, FILE WHAT IS NEW. One ticket per site whose CONFIRMED median came in under 95 on either strategy, and one ticket per site that came back UNMEASURED or that the API refused. A screening median under 95 that the confirming pass cleared is not a failure and gets no ticket - say so in the summary instead. Tickets go in bradley-t-t/intelligence with the label `maintenance` (create it with `gh label create maintenance --color a2eeef --repo bradley-t-t/intelligence --description "Recurring maintenance findings"` if it does not exist):

    tickets issue create --repo bradley-t-t/intelligence \
      --label maintenance \
      --title "<entry name>: PageSpeed dropped below 95" \
      --body "The <mobile|desktop> median came in at <n> (previous <m>, measured <date>).

    Screening runs were <list>. This was confirmed by a second five-run pass: <list>, median <n>.

    The largest opportunity Lighthouse names is <title>, saving <ms>ms."

The confirming runs go in the body because the run that works this ticket needs to know the failure was already reproduced once, and how wide the spread was. Without them it re-derives the whole thing before it can trust the number.

Do not open a duplicate ticket: before filing, `tickets issue list --repo bradley-t-t/intelligence --label maintenance --state open --search "<entry name>: PageSpeed"` and skip any that already exists open, whatever label it holds.

THOSE TWO CASES ARE THE WHOLE LIST. A site whose confirmed medians both clear 95 files nothing, however wide the runs behind them ran and however exactly the median landed on the bar. A spread worth writing down is worth writing down in the summary, and that is where it goes.

`maintenance` is not a notebook. It is the error routine's queue, its tick reads that queue every ten minutes, and a ticket wearing the label wakes a full turn on the strongest model. A turn that arrives to find nothing failing has nowhere to put the finding but `cannot-fix`, and a `cannot-fix` nobody can fix ends as an alert on the owner's Systems Index.

STEP 5 - Land the change on main. If any figure changed, or any `measured` date advanced, or the provenance record moved, land it as /home/sunday/ship/SHIP.md says, with the arming rule below. Stage src/constants/portfolio/PortfolioConstants.js and src/constants/portfolio/portfolio-provenance.json together - the gate reads them against each other, so a commit carrying one without the other fails its own check. Commit with a plain message ("Re-measure every portfolio site and record today's scores").

ARM THE PULL REQUEST BEFORE YOU WAIT ON IT. The moment it exists, and before you look at a single check, run `gh pr merge <n> --squash --auto`. An armed PR merges itself the instant `check` goes green, and it does not need you alive to do it. That one call decides whether being killed at 59 minutes loses the change or loses nothing. Arm first, then watch - never watch first.

Waiting is still worth doing when you have the minutes, because the green `push` run on the merge commit is the only real proof the site is live. So wait on the run itself, never on a timer: `timeout <seconds> gh run watch <id> --exit-status`, where the seconds are the smaller of 590 (the longest one command may run) and what the clock leaves above five minutes, and call it again while that budget lasts. `gh run watch` prints each step as it moves, so a dead wait cannot pass for a patient one. A sleep or a polling loop is refused by a hook on this machine. Stop waiting when the remaining budget drops under about five minutes. Never merge past a red check, and never `--admin` your way through one.

If you run out of clock with the PR still open, that is a finished job with its last step armed rather than a broken one - say in the summary which PR you left armed and unmerged, and let the status line stay `ok`. An armed PR is not an attention case. An unarmed one is.

If nothing changed and no entry advanced its date, land nothing.

STEP 6 - Finish with a summary, and then a status line. The summary comes first: per entry, name the previous mobile and desktop and the fresh ones, flag any whose CONFIRMED median came in under 95, name every screening median a confirming pass overturned and what it cleared at, and name every ticket filed, every ticket closed at step 4, and every PR opened. If a step could not be completed, say which one and why, in plain terms, rather than reporting the run as finished.

Then, as the very last thing you print, exactly one line, in one of these two shapes:

  ROUTINE-STATUS: ok
  ROUTINE-STATUS: attention <one plain sentence naming what a person has to do>

Write the attention sentence the way you would text a friend who owns the sites but has never seen the machinery: plain English, under 20 words, what is wrong and what to do. It becomes the headline of an alarm email, so nothing technical goes in it - no IP addresses, server or file names, ticket or version numbers, error codes, commands or jargon. The details belong in the summary above it.

The runner reads that line and emails the owner only for attention; on ok it says nothing and the run's own log and status file carry it instead. Say attention only for something a person has to act on: a site you could not measure at all, a PageSpeed key that would not authenticate, a ticket you could not file or close, or a step you could not complete. A site that came in under 95 is not one of them - that files a ticket, the error routine works it, and the ticket is the thing that carries it from here. A ticket step 4 left alone is not one either, parked ones included: a ticket you were right not to touch is the rule working, and an `unresolved` one is already on the attention board, which is the notifying channel, so raising it here only repeats that every morning until somebody closes it by hand. A run that ends without this line is treated as attention, because a turn that died before its last line and a turn with nothing to report must never look alike.

A DEFECT IN THE TOOLING GETS A TICKET, NOT A SENTENCE IN THE SUMMARY. When a step fails for a reason a person has to fix in code — an API that changed shape, a script that no longer does what it says, a check that cannot pass — file it in the queue the same way step 4 does before finishing, and say in the summary both that you worked around it and that you filed it.
