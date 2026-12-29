---
name: redesign
description: Redesign an existing website from its codebase - work out what the site is for, draw three mockups of its main one or two pages (or of the one part I name, such as the nav bar, footer or a form), stop once to show me them side by side and ask which one I want, then fully build only the one I pick across the whole site without asking again, prove nothing broke, and put it live. Use on /redesign, or "redesign this site", "re-layout", "reimagine this website", "give this site a new look", "make this site better", "this site looks dated". Not for one small visual fix, or a site with no code yet.
argument-hint: "[repo or site] [what I already know I want] [just pick | check with me on every page | plan only] | review <file or url>"
---

# redesign

Keep what the site does and says that matters. Question everything about how it is arranged. Justify each change by what the visitor came to do.

You stop once, at step 4. The board reaches me within 1h 30m of my request: `RedesignCheckService.mjs start` sets that clock in step 1, and once it is spent and all three mockups are shot, `RedesignCheckService.mjs` refuses more shooting and says to build the board. Everything after it is yours to decide.

- **"just pick"**: skip the stop. Choose the mockup you would have recommended and go on.
- **"check with me on every page"**: stop again after each page. Any other extra stop has to be one I asked for.
- **"plan only"**: do steps 1 to 4 and end there.
- **"review <file or url>"**: run only "Review a design" below on that visual and report its score.

Every update I get during a run leads with "N of M pages done", counted against `pages.md` in the run folder, and the time since the run started; before the board, it also carries the line `node $C start <run folder>` prints ("Xh Ym of 1h 30m to the board"). A fault found outside the redesign (a broken script, a bad record, another site) gets one line at the end of the update and is not worked in the run.

## 1. Set up

Start with what I changed on the sites already redesigned:

```bash
python3 ~/.claude/hooks/RedesignLessonsService.py left      # must end "unsorted: 0"
```

Sort each ask it lists, the way "What it learns" below says, until it reads 0. Then take the newest line in `runs.md` beside this file and read the git history of that site since its commit: a fix or revert to a redesigned page that no ask explains is a lesson too. If `~/.claude/state/redesign/hook-error.txt` exists, the hook that collects my changes failed; fix it and delete the file.

Then read `lessons.md` beside this file and apply every line.

Read "The standard" in `~/.claude/skills/conventions/SKILL.md` before writing any file. Every file a redesign creates, moves or renames follows it: its layer and domain folder, its name and suffix, its comments, and MD files only in the top `.agents/` folder. The mockups are not part of the site and stay in the run folder. Only the standard applies: don't run `/conventions`, and leave files the redesign doesn't touch where they are.

Work in a worktree on a branch of its own off fresh `main`. Check that no other session is changing the same site. The run folder is `~/.claude/state/redesign/<repo>/`; `<repo>` is the repository's name on GitHub. The photographs, brief and rules go there, never in the repo. Before anything else, write `pages.md` there: the start time, then each page I asked to be redesigned, one route a line, or every route when I named none. When I name one part of the site (the nav bar, the footer, a form), the run is part-scoped: `pages.md` holds `Scope: <part> | <CSS selector>` and then every route the part appears on, and from there on only that part changes and only that part is boarded. The pages around it stay as they are. If it already holds a run with no line in `runs.md`, carry on from what it has. A folder with a line there belongs to a site being redesigned again: read its `rules.md` first, because it holds what I have asked for on that site since.

Start the site locally. Photograph the local site, not the live one, so the visits stay out of its analytics:

```bash
C=~/.claude/skills/redesign/RedesignCheckService.mjs
node $C start <run folder>                      # right after pages.md: the clock to the board
node $C links <run folder> http://localhost:<port>
node $C shoot <run folder> before --base http://localhost:<port> --routes /,/about,...
```

In a part-scoped run add `--part '<selector>'` to every `shoot`: the board picture becomes that part alone on each route, and `<route>-<size>-page.jpg` keeps the whole page it sits on for the review.

Take the route list from the code's router and the sitemap as well as `links`, because a page nothing links to is still a page. For many pages built from one template, shoot three: the shortest, the longest and a typical one.

## 2. Understand it

Look at every photograph, at both sizes. Code can't tell you a page is ugly. Read the components, styles, content and data behind the pages, and any design or brand notes in the repo.

Write `brief.md`, short enough to read on one screen:

- Who comes to this site, and what they want when they arrive.
- The one thing each page has to get them to do.
- What works and stays.
- What is wrong, worst first, each with the page and what you saw there. "Feels dated" is not a finding; "the phone number is below three screens of text on a phone" is.
- Pages to merge, cut or add, and why.
- What is missing: a question a visitor would ask that no page answers.
- What will not change: addresses, forms and where they send, payments, sign-ins, tracking, search listings, the logo, and facts.

Never invent a fact, a number, a review, a client or a photo to fill a layout. Where the design needs one the site doesn't have, design without it and name it in the brief.

## 3. Draw three mockups

Pick the one or two pages that matter most, usually the home page and the page that earns the money. Draw exactly three mockups of them. A mockup shows how the page would look and is not a working version: nothing is built in the site's code before I pick, and no mockup gets a branch or a worktree.

- Each mockup is plain HTML and CSS in the run folder, `mockups/a/`, `mockups/b/` and `mockups/c/`, with one `index.html` at each page's own route (`mockups/a/index.html` for `/`, `mockups/a/services/index.html` for `/services`). It holds the site's real words, logo, photographs and icons, at both sizes. Menus, forms and buttons are drawn and do nothing.
- Stop at what the pictures need. No components, no data, no other pages, no hover, loading or error states: those are built once, for the mockup I pick.
- Mockups differ in structure: what comes first, how the page is ordered, how dense it is, how you move around. The same layout in other colors is one mockup, not two.
- Start each from what the visitor needs, not from the layout that is there. At least one should be bolder than you expect me to choose.
- At least one opens on something true about this business that no other company could use, drawn from its own facts (a real map, its rates, its sites), before any photograph or menu. I have picked that one every time; recommend it unless something on the page speaks against it.
- Include the header, the footer and one inner section, because every other page will inherit them.
- Draw only what the site's code can really be built to do, because the one I pick is built to match its picture.
- Shoot each one, and put each through "Review a design" below before I see it:

```bash
python3 -m http.server <port> --bind 127.0.0.1 --directory <run folder>/mockups/a    # one port each for a, b and c
node $C shoot <run folder> a --base http://localhost:<port> --routes /,/services
```

- In a part-scoped run the mockups are of that part only, each drawn in place on a still copy of the real pages it sits on, with the same CSS selector so `--part` finds it; the header, footer and inner section line above does not apply, and nothing outside the part changes. Before drawing, list what each route the part sits on already shows (a map, a phone number, a menu, a form), and give no mockup anything on that list.

## 4. Stop, show and ask

This is the one stop. Write `notes.json` as `{"a": {"name": "A: <name>", "line": "<what it does better>"}}`, with a line for each of the three, and build the board:

```bash
node $C board <run folder> before a b c --routes /,/services
```

In a part-scoped run every label is shot with `--part`, so the board shows the part and nothing else. Open `board.html` for me and send it with SendUserFile. Put the three mockup pictures themselves in the chat too, one for each at a readable size, before the question. Say plainly that they are mockups and nothing is built yet. Then show the brief and ask with AskUserQuestion, up to four questions in the one go. Where that tool is missing, end the turn on the questions.

- The first question is always which mockup to build, with your recommendation first and why. I can mix them.
- The others are only choices that change the rest of the site and that I can see: before against after, or one option against another, each on the board. Navigation, how dense pages are, and merging two pages are typical. Draw and board a comparison for each one, as a mockup.
- Anything you can't show me, decide yourself and put in the brief, where I can correct it.

Build nothing while you wait, not even the one you recommend. My answer is final for the run. Fold it in and go, without showing me again. What I don't mention, I accept.

## 5. Write down what I chose

Before any other page, write `rules.md`: my answers in my words, then what they mean. Colors, type sizes, spacing, corner and border style, buttons, header and footer, section patterns, how photos are used, how dense pages are, what moves and what doesn't, the tone of the words, and what I turned down and why. Make each one something a reviewer can check on a page.

Put what I agreed to move or drop in `settled.json`: `{"moved": {"/old": "/new"}, "dropped": ["/gone"]}`. Only what was in the brief I saw goes in it. Each moved page gets a permanent redirect.

Build only what I chose, for real, in the worktree from step 1. The other two mockups are never built. Stop the mockup servers and leave the pictures in the run folder, because the finished pages are checked against them.

Start the clock: `node $C budget <run folder>` writes `budget.json` there, 3 hours from now and 2 review rounds. It is written once; a later call only reports what is left.

## 6. Autopilot

No more questions. In a part-scoped run the work is the chosen part on every route in `pages.md`, and no other page or element changes. A page that needs something `rules.md` doesn't cover gets the closest fit to what I chose; add it to `rules.md` so the next page matches, and list it at the end.

1. The colors, type and spacing as shared values, then the shared components, then the pages I saw in the mockup, fully working with the site's real data and forms. Shoot them and fix them until they match the picture I chose at both sizes. Write them from the site's own components, not by pasting the mockup's HTML in.
2. Then the other pages, most visited first. Give separate pages to helper agents at the same time, each with the brief, `rules.md`, the pictures of the chosen mockup and of the pages built from it, the files it alone owns, and the order to read "The standard" in `~/.claude/skills/conventions/SKILL.md` first and follow it. The same small edit across many files goes to `/locust`.
3. Design every state a visitor can meet: empty, loading, error, long names, no photo.
4. Take out the old styles and components nothing uses any more.

Hold every page to these:

- What the page is for is clear, and its main action is reachable, without scrolling on a phone.
- One thing leads on each screen. If everything is loud, nothing is.
- Layout follows the content. No row of three matching cards because there was room for one, no box inside a box, no section that only fills space.
- It looks like this business and could not be another one's site with the name changed. No stock purple gradients, no emoji as icons, no invented statistics.
- Text reads easily: 16px or more for body, lines under about 75 characters, strong contrast.
- Everything works by keyboard and by thumb, and nothing depends on hover.
- Motion is short, has a reason, and stops for people who ask for less.
- Words state what a thing is and how to use it, never that the site is new or redesigned.

## 7. Prove it

Run these until all of them pass, each pass one round. Open every round, the first included, with `node $C round <run folder>`. It refuses once the 3 hours or the 2 rounds in `budget.json` are spent, and then no new review or re-check starts: land what passes with `/ship` and put every fault still open in one line of the closing report. Only a fail that breaks the site (`breaks` over 0, a lost form, payment or page) may hold the landing, and fixing it is the one thing done after the refusal.

```bash
node $C round <run folder>                       # exit 1: budget spent, go to step 8
node $C shoot <run folder> after --base http://localhost:<port> --routes <every old route and every new one>
node $C compare <run folder> before after        # must print breaks: 0
```

- **Speed and access:** `npx lighthouse` on the production build, phone settings, for each kind of page. Performance and accessibility are 95 or more, or no lower than before where the site was already under.
- **Forms:** fill in each one on the local site as far as it goes without sending anything to a real person, and confirm it still posts to the same place with the same fields.
- **A separate reviewer:** a fresh agent that built none of it gets the brief, `rules.md`, `settled.json` and both sets of photographs and the pictures of the mockup I chose. For every page it answers three things: does it match the mockup I chose, does it do its job better than the old one, and does it look finished at both sizes. It also scores every page against the bar in "Review a design" below, each line pass or fail with the place it saw. It also checks that `settled.json` holds only what I agreed to. Each "no" names the page and the reason, and goes back to be fixed.

`breaks: 0` only says nothing was lost. The reviewer is what says it got better, and my answer at the stop is what both are measured against.

## 8. Land it

Land it with `/ship`, and look at the live pages once it is up. Run the whole landing in the foreground of this turn: wait on the pull request's check with `gh run watch <id> --exit-status` as a plain blocking call, never `run_in_background` and never a background job whose notice is left to wake a later turn, merge the moment it is green, then watch the push run on the merge commit the same way. The turn does not end while the check is pending or the pull request is open; "it goes live once the check is green" is not a landing. It ends with the merge made and the live pages looked at, or with the check red and the reason. If the repo has an `agents` folder, put the lasting part of `rules.md` in its instructions in the same pull request, so later pages match.

Then add one line to `runs.md` beside this file, creating it on the first run: `- YYYY-MM-DD | owner/repo | live commit | what I chose | what I turned down | started HH:MM | landed HH:MM`, the start from `pages.md` and the land time from the merge. Keep the newest 20. That line is also what keeps the site watched for changes I make later.

Report the live address, what I chose, the calls you made that I would want to know about, and the before and after of the main pages.

## Review a design

Any visual made for me (a mockup, a sheet, a screen, a page, a board) passes this before I see it, inside a redesign run or on its own:

1. Render it at full size, and for a part (a nav bar, a footer, a form) also the whole page it sits on, at 1440 wide and at 390 wide for anything that runs in a browser, and screenshot it (`node ~/.claude/skills/redesign/RedesignCheckService.mjs shoot` for a site; headless Chrome `--screenshot` for one file). The screenshots go in `~/.claude/state/redesign/<repo>/` inside a redesign run, and in `~/.claude/state/redesign/review-<name>/` for a review on its own, and stay there: disk upkeep keeps the newest five folders in `~/.claude/state/redesign/` and reports any other folder in `~/.claude/state/`.
2. A fresh agent that did not make it gets the screenshots and this bar, and scores each line pass or fail with the place it saw:
   - High fidelity: finished type, spacing and alignment, nothing that reads as a wireframe or placeholder.
   - Real components and one real icon library, no hand-drawn stand-ins and no emoji.
   - No empty columns or panels, no clipped, overlapping or cut-off text, nothing running off the edge.
   - Text readable at its size, with strong contrast.
   - Density: type, padding and card sizes no larger than the business needs; nothing reads bulky at 1440 or 390.
   - Color: every accent comes from the business's own logo or brand, never one picked for the redesign.
   - Recognised marks: wherever it names Google, BBB, Facebook, Instagram, Yelp or a similar service, it shows that service's real logo from the icon library, not a text link.
   - Labels: navigation items and buttons in Title Case.
   - No repeats: seen in place on every page it sits on (the `-page.jpg` pictures in a part-scoped run), it adds no feature, link or block that page already shows: two maps, two phone numbers, two copies of one menu.
3. Fix every fail and score again until every line passes. Show me the visual with the screenshot path and the passing score.

## What it learns

Each lesson in `lessons.md` is one thing that would hold on any site, with the date and what showed it, in as many words as it needs. There is no limit on how many there are. Read them all before adding one: when one covers the same thing, add to it, keeping every fact and all the evidence. One leaves when it is no longer true or a rule covers it, never to make room. A lesson seen twice becomes a rule in this file and its lines are deleted.

They come from two places:

- **What I pick and turn down at the stop.** Write down the taste behind it, so the next site's mockups start closer.
- **What I change afterward, in any session.** The hook `~/.claude/hooks/RedesignLessonsService.py` watches every site with a run folder or a line in `runs.md`. When a turn changes files on one, it saves what I asked for and sends the turn back once to be sorted:

```bash
python3 ~/.claude/hooks/RedesignLessonsService.py sort <id> every "<lesson>"   # any site: into lessons.md
python3 ~/.claude/hooks/RedesignLessonsService.py sort <id> site "<rule>"      # this site only: into its rules.md
python3 ~/.claude/hooks/RedesignLessonsService.py sort <id> no                 # not about the design
```

Sort by what was wrong underneath, not by the one element. "Make this button bigger" on one page may mean "main actions come out too small on phones", which holds everywhere. The test is whether I would want it on a different business's site. A client's own brand, facts or preference is never `every`. When you can't tell, sort it `site`: a second site that needs the same thing settles it.
