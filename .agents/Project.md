# Project

This repo holds the services a Raspberry Pi runs to watch the TaylorURL sites, plus two services on the Mac mini.

## What runs where

- The Pi is `sunday-pi` on the LAN and `sunday` over Tailscale. It keeps America/Chicago time.
- Each live site carries a snippet that sends browser errors to the Pi. Each distinct error becomes a ticket.
- The Pi also checks each site every minute and serves the public status feed. It reads client billing in Stripe each morning, checks the owner's machines over SSH, clears junk off them each night, and keeps Claude set up the same on both Macs and the PC.
- Scheduled Claude Code routines on the Pi work the error tickets, do site maintenance, keep the repos in order, update the sales pipeline, update OneTickBot, keep Syntax in step with the AI services and review the routines each night.
- The reporter, the uptime monitor, the device guard and disk upkeep are systemd units and timers. The rest are cron entries.
- `mac-cli-runner/services/runner/MacCLIRunnerService.py` runs on the Mac mini (`trenton-mini`), not the Pi. It lets an SSH session run the Supabase CLI with the Mac's keychain login, and lends SSH shells the GitHub login through a socket (`~/.zshenv` sources `remote-shell.zsh`, which puts a new one in `GH_TOKEN` for every shell and keeps it out of any app started with `open`), so git and gh work there with no token on disk. `mac-cli-runner/install.sh` installs it as `~/.local/share/mac-cli-runner/mac_cli_runner.py`; keep that installed name, because the LaunchAgent and `~/bin/mac-supabase` name it.
- `desktop-upkeep/services/desktop/DesktopUpkeepService.py` runs on the Mac mini every 5 minutes. Once nobody has used the keyboard or mouse for 10 minutes it hides the apps jobs read from, quits any other app unused for an hour, and cancels, never approves, a prompt that has waited 10 minutes. It also keeps the screen on and the screen saver off so the Mac mini never locks, and reports a locked screen. `desktop-upkeep/install.sh` installs it as `~/.local/share/desktop-upkeep/desktop_upkeep.py`; run it again on the Mac mini after a change.

## Installed names never change

- The Pi runs installed copies, not a checkout. Services run from `/home/sunday/<service>/`.
- `error-reporting/constants/routines/installed.tsv` pairs each repo file with its installed path, and is the only such list.
- Never change an installed path. Crontab lines, systemd units, other repos and the routine prompts name installed paths. A repo move changes only the source column of its row.
- Python modules import each other by installed name (`import server_feed`, `import owner_config`). The round check resolves imports in the layout installed.tsv builds, not in the repo tree.

## Secrets and config

- Never commit a secret. The GitHub token is in each service's `config.json`. Other keys come from the credential store through `services/credentials/CredentialService.py` when a script runs. Call it as `~/bin/with-credential.py` on every machine: on the Pi, installed.tsv copies it there; on the Mac, `~/bin/with-credential.py` is a symlink to this file in the primary checkout, so re-point the link whenever this file moves.
- This repository is public. What names a person, a client's private business or the owner's employer lives in `~/.config/owner/intelligence/` instead, at the path it would have here. `ProfileConfig.py overlay` lays a private file over its public twin: `routine-install.sh` does it as it installs, and `SystemRegistryService.py` does it for the systems register and its charts. A private system is changed in that folder, never in a commit. `private-sync.sh` keeps the folder the same on every computer each hour.
- Tickets are rows in the owner's own Supabase project, not GitHub issues. GitHub issues are switched on, and nothing here reads them. `services/tickets/TicketService.py`, installed as `tickets` on the Pi, takes the arguments `gh issue` takes.
- The owner's names and settings come from `error-reporting/constants/profiles/ProfileConfig.py`, installed as `owner_config.py` and read by that name across the services. It takes `$OWNER_CONFIG`, or `~/.config/owner/owner.json`, and an unset key falls back to its `DEFAULTS`, which name nobody. `get <key> [default]` prints one value by dotted key, `path` the file in use, `show` the merged settings, and `render <file> [name]` a prompt file with those values filled in.
- The real `config.json` files live only on the Pi. A `config.example.json` beside a service shows the shape.
- `.skills` is a generated copy of the owner's skills. Change a skill in `~/.claude/skills` on the Mac mini, or in Systemizer for `/systems` and `/system`. `.claude-plugin/marketplace.json` is generated too: it names the commit the Claude account loads the skills from.
- A deploy never touches `config.json`, `state.json` or other data files on the Pi.

## Landing

- Land by `error-reporting/services/ship/SHIP.txt`: one branch off `main`, one pull request, squash merge. `main` is the only long-lived branch.
- A squash merge's commit message is the pull request's title and body, so the body is held to the same bar as a commit message. The shared check refuses a commit message that names an AI vendor in certain shapes, and two of them are a bare domain: `claude.ai` and `anthropic.com`. A pull request about a cloud task is where this bites, because naming the thing is the obvious way to describe it. Write "the cloud task" or "the assistant's web app" in the title and body instead, and keep the domain to the files, which the check does not read. The pull request's own run cannot catch it: that run reads the branch's commits, and the body does not become a commit message until the merge, so the first thing to fail is the push run on `main` - after the merge, where it can no longer be fixed without rewriting history.

## Other files

- Read `Deploy.md` before copying anything to the Pi, or when a service looks broken.
- Read `Services.md` before changing a service, its schedule or the ticket labels.
- Read `Sites.md` when adding a site to error reporting or the status page.
