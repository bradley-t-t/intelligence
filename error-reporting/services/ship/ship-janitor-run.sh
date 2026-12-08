#!/usr/bin/env bash
# Nightly: runs ShipJanitorService.py (installed as ~/ship/ship-janitor.py) over ssh on the Mac and
# the PC, and here on the Pi over every checkout in the home folder, push only, so a commit that exists
# on one disk alone reaches GitHub, and a commit another agent's reset or branch delete left behind is
# rescued and counted under "dropped". A branch origin deleted is not pushed back while a checkout holds
# nothing beyond the head it was deleted at; each one is named under "kept". Merges what they print into ~/ship/janitor.json. A machine that is
# asleep is not an error.
set -uo pipefail

SHIP=/home/sunday/ship
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
OWNERS=$(python3 /home/sunday/bin/mtoa_config.py get github.owners | python3 -c 'import json,sys; print(" ".join(json.load(sys.stdin)))')

for host in trenton-mac trentons-desktop; do
  timeout 1800 ssh -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=15 "$host" \
    "python3 - $OWNERS" < "$SHIP/ship-janitor.py" > "$TMP/$host.json" 2> "$TMP/$host.err"
  echo $? > "$TMP/$host.code"
done
timeout 1800 python3 "$SHIP/ship-janitor.py" --root=/home/sunday --push-only $OWNERS > "$TMP/pi.json" 2> "$TMP/pi.err"
echo $? > "$TMP/pi.code"

python3 - "$TMP" "$SHIP/janitor.json" <<'PY'
import datetime, json, os, sys
tmp, out = sys.argv[1], sys.argv[2]
merged = {"at": datetime.datetime.now().isoformat(timespec="seconds"), "machines": {}, "unreachable": [],
          "pushed": [], "swept": [], "left": [], "errors": [], "dropped": [], "kept": []}
for host in ("trenton-mac", "trentons-desktop", "pi"):
    code = int(open(os.path.join(tmp, host + ".code")).read())
    err = open(os.path.join(tmp, host + ".err"), errors="ignore").read().strip()[-300:]
    try:
        got = json.loads(open(os.path.join(tmp, host + ".json")).read().strip().splitlines()[-1])
    except (IndexError, ValueError):
        got = None
    if got is None and code == 255 and host != "pi":
        merged["unreachable"].append(host)
        merged["machines"][host] = "unreachable: " + (err.splitlines() or ["no answer"])[-1]
        continue
    if got is None:
        merged["errors"].append("%s: exit %d, %s" % (host, code, err))
        merged["machines"][host] = "failed"
        continue
    merged["machines"][host] = "%d checkouts" % got["checkouts"]
    for key in ("pushed", "swept", "errors", "dropped", "kept"):
        merged[key] += ["%s: %s" % (host, item) for item in got.get(key, [])]
    merged["left"] += [dict(item, host=host) for item in got["left"]]
json.dump(merged, open(out + ".tmp", "w"), indent=1)
os.replace(out + ".tmp", out)
print("%s pushed %d, swept %d, left %d, kept off origin %d, unreachable %s" % (merged["at"], len(merged["pushed"]),
      len(merged["swept"]), len(merged["left"]), len(merged["kept"]), ", ".join(merged["unreachable"]) or "none"))
for item in merged["kept"]:
    print("kept: " + item)
# A machine asleep is a normal night, so it is named but not attention.
skipped = " (%s unreachable, skipped)" % ", ".join(merged["unreachable"]) if merged["unreachable"] else ""
# A commit one agent's reset or branch delete left behind is work another agent lost unaware: it is rescued to
# origin and raised, so the collision is counted and somebody looks at it, not found later by tripping on it.
problems = ["%d errors" % len(merged["errors"])] if merged["errors"] else []
if merged["dropped"]:
    problems.append("%d dropped commits rescued (%s)" % (len(merged["dropped"]), "; ".join(merged["dropped"])[:600]))
if problems:
    print("ROUTINE-STATUS: attention %s%s" % ("; ".join(problems), skipped))
else:
    print("ROUTINE-STATUS: ok" + skipped)
PY
# A merge that crashed has printed no status line of its own.
[ $? -eq 0 ] || echo "ROUTINE-STATUS: attention merge step failed, janitor.json not updated"
exit 0
