# Deploy

A deploy copies files to the Pi. `deploy.sh` reads `error-reporting/constants/routines/installed.tsv` for where each file goes, and `push` restarts only what changed.

## Commands

Run `push` and `units push` from a clean checkout of `origin/main`. `deploy.sh` refuses to send anything else.

```bash
deploy/deploy.sh check          # what differs between this checkout and the Pi
deploy/deploy.sh diff <file>    # the diff for one file
deploy/deploy.sh push <subset>  # copy changes over and restart what changed
deploy/deploy.sh units [push]   # compare or push the systemd units
```

- A `push` subset is matched against source paths relative to `error-reporting/`. Sources in `installed.tsv` are relative to the top of the repo.
- Give `push` a path substring that names only the files to send. A bare `push` sends every mapped file that differs, including ones that differ on the Pi on purpose.
- `units` renders `services/*/*.service` and `services/*/*.timer` to `/etc/systemd/system/` under the same names.
- A new file the Pi runs needs a row in `installed.tsv`. A file with no row does not travel. That list is also what the hourly installer reads, so there is one list and not two.
- `check` also compares the routine list the public feed serves. `ROUTINES` in `ServerFeedService.py` is live only where the host's profile leaves `host.routines_feed` unset; where it is set, the feed replaces the whole list with it. Matching files therefore do not mean a matching feed, so `check` reads both and names every row they disagree on. Rows only the host holds are allowed and reported as extra; anything else is drift, and the fix is to change `ROUTINES` and `owner_config.py set host.routines_feed` together. `deploy/routines-feed-check.py` is what compares them, and it reads `ROUTINES` as source text through `ast`, never by importing the module: the import would pull in the profile reader, which is installed on the Pi and absent from a checkout. It exits 0 when the two agree, 1 when they do not and 2 when it could not compare.

## When something looks wrong

```bash
error-reporting/services/uptime/HeartbeatService.py check
curl -s https://sunday.tail1f78d7.ts.net/healthz
ssh sunday-pi "systemctl status error-reporter"
ssh sunday-pi "journalctl -u error-reporter -n 50"
ssh sunday-pi "tail -20 /home/sunday/routine-logs/deliver.log"
```

`HeartbeatService.py check` fails when the status feed has not been rebuilt in 15 minutes. That catches a Pi that is up but stuck, so run it before trusting a quiet night.
