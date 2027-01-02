#!/usr/bin/env python3
"""The one list of the owner's personal repos: `gh repo list bradley-t-t` read live, no forks, no
archived, minus every repo in NOT_HIS. Every run over his repos takes its set from here.

  PersonalReposService.py                     print the set, one owner/name a line
  PersonalReposService.py check REPO...       exit 1 and name each repo the set does not hold
  PersonalReposService.py check --named REPO  pass: he named that repo himself

Repo code imports it: `not_his(full_name)` and `personal()`."""
import json, subprocess, sys

OWNER = "bradley-t-t"
# Repo names that belong to someone else under any owner this account can reach: never in a list, sweep,
# count or change over the personal repos. Lower case.
NOT_HIS = {"tiretracker"}


def not_his(full_name):
    return full_name.split("/")[-1].lower() in NOT_HIS


def personal():
    out = subprocess.run(["gh", "repo", "list", OWNER, "--limit", "500", "--no-archived",
                          "--json", "nameWithOwner,isFork"],
                         capture_output=True, text=True, timeout=120, check=True).stdout
    return sorted(r["nameWithOwner"] for r in json.loads(out)
                  if not r["isFork"] and not not_his(r["nameWithOwner"]))


def main(args):
    if not args:
        print("\n".join(personal()))
        return 0
    if args[0] != "check" or len(args) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    if args[1] == "--named":
        return 0
    held = {r.lower() for r in personal()}
    refused = [r for r in args[1:]
               if ("/" in r and r.lower() not in held)
               or ("/" not in r and "%s/%s" % (OWNER, r.lower()) not in held)]
    for r in refused:
        print("refused: %s is not one of his personal repos" % r)
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
