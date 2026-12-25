#!/usr/bin/env python3
"""Storage Upkeep: counts what breaks the storage standard in every database each night, adds missing
foreign key indexes, retires dead tables and indexes, and keeps one ticket per database until it counts 0.
Run on Sunday under with-credential.py: storage_upkeep.py [--dry-run]. Prints one ROUTINE-STATUS line."""
import json
import os
import re
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
# Installed, every module sits beside this file; in a checkout the settings are in the constants folder.
sys.path[:0] = [BASE, os.path.expanduser("~/bin"), os.path.join(BASE, os.pardir, os.pardir, "constants", "storage")]
from StorageUpkeepCodeService import code, whole_rows  # noqa: E402
from StorageUpkeepConfig import API, DRY, HOME, STATE, TODAY  # noqa: E402
from StorageUpkeepPostgresService import count_postgres  # noqa: E402
from StorageUpkeepReadService import Unreadable, call, supabase_token  # noqa: E402
from StorageUpkeepSQLiteService import count_sqlite, database_files  # noqa: E402
from StorageUpkeepTicketService import body_for, exempted, tickets  # noqa: E402

CONFIG = next((p for p in (os.path.join(BASE, "storage.json"),
                           os.path.join(BASE, os.pardir, os.pardir, "constants", "storage", "storage.json"))
               if os.path.isfile(p)), None)

# What the door reads. One of these on a table the count had never seen means the door let it through.
DOOR_RULES = {"name", "primary_key", "created_at", "timestamptz", "jsonb", "money", "rls", "fk_index"}


def main():
    try:
        with open(CONFIG) as handle:
            conf = json.load(handle)
        state = {}
        if os.path.isfile(STATE):
            with open(STATE) as handle:
                state = json.load(handle)
    except (OSError, TypeError, ValueError) as error:
        print("ROUTINE-STATUS: attention Storage Upkeep could not read its list or its record: %s" % error)
        return 0
    os.makedirs(HOME, exist_ok=True)
    memories, stores, notes, unread, wanted, counted = state.setdefault("stores", {}), dict(conf["stores"]), [], [], {}, set()
    unlisted = []
    try:
        live = {p.get("ref") or p["id"]: p for p in call(API + "/v1/projects", supabase_token())}
        for ref, project in live.items():
            if ref not in stores:
                stores[ref] = {"name": project["name"], "how": "supabase", "mode": "report"}
                unlisted.append(("unlisted", project["name"], "is a live Supabase project that storage.json does not list"))
        for ref in [r for r, s in stores.items() if s["how"] == "supabase" and r not in live]:
            unlisted.append(("unlisted", stores.pop(ref)["name"], "is listed and this sign-in cannot see it"))
    except Unreadable as error:
        unread.append("the project list: %s" % error)
    files, away = database_files()
    unlisted += [("unlisted", path, "is a database file that storage.json does not list")
                 for path in sorted(files - set(stores))]
    # A closed MacBook is normal; the always-on machines not answering is not.
    unread += ["%s did not answer" % name for name in away if name != "macbook"]

    folders, stars, may_retire = {}, {}, False
    try:
        folders, missed = code(conf)
        unread += missed
        may_retire = bool(folders) and not missed
        stars = whole_rows(folders, stores)
    except (Unreadable, subprocess.TimeoutExpired, OSError, ValueError) as error:
        unread.append("the code: %s" % error)

    leaks, totals = [], {}
    for ref, store in stores.items():
        memory = memories.setdefault(ref, {})
        try:
            if store["how"] == "sqlite":
                faults, names = count_sqlite(ref, store)
            else:
                faults, names = count_postgres(ref, store, conf, memory, folders, stars, may_retire, notes)
        except (Unreadable, KeyError, TypeError, ValueError, subprocess.TimeoutExpired) as error:
            unread.append("%s: %s" % (store["name"], str(error) or type(error).__name__))
            continue
        faults = [f for f in faults if not exempted(conf, store, f)]
        if "tables" in memory and store["mode"] == "fix":
            new = set(names) - set(memory["tables"])
            leaks += [(rule, "%s.%s" % (store["name"], what), words) for rule, what, words in faults
                      if rule in DOOR_RULES and re.split(r"[.(]", what)[0] in new]
        memory["tables"], memory["faults"], totals[store["name"]] = names, faults, len(faults)
        if store["mode"] == "fix":
            counted.add(ref)
            if faults:
                wanted[ref] = ("%s breaks the storage standard" % store["name"], body_for(store, faults))
    if not any(u.startswith("the project list") for u in unread) and not [a for a in away if a != "macbook"]:
        counted.add("list")
    if unlisted:
        wanted["list"] = ("The storage list does not match what is live", "\n".join("- `%s` %s" % f[1:] for f in unlisted) +
                          "\n\nAdd or remove its line in `error-reporting/constants/storage/storage.json`, or remove the file "
                          "if it is a leftover copy. The nightly count closes this once both sides match.\n")
    if leaks:
        wanted["door"] = ("New tables got past the storage door", "\n".join("- **%s** `%s` %s" % f for f in leaks) +
                          "\n\nThese tables are new since the last count and break a rule the door reads. Find how each was "
                          "made and close that way in `~/.claude/hooks/StorageDoorService.py` on the Mac mini, which the Claude sync copies to the other machines.\n")
    try:
        # A door ticket stays until the door is fixed, so a quiet night does not close it.
        said = tickets(conf, wanted, counted)
    except (Unreadable, subprocess.TimeoutExpired, ValueError) as error:
        said = []
        unread.append("the tickets: %s" % error)
    state["counts"] = dict(list(state.get("counts", {}).items())[-89:], **{TODAY.isoformat(): totals})
    if not DRY:
        with open(STATE + ".new", "w") as handle:
            json.dump(state, handle, indent=1)
        os.replace(STATE + ".new", STATE)

    print("storage upkeep%s: %s" % (" (dry run)" if DRY else "", ", ".join("%s %d" % kv for kv in totals.items())))
    for line in notes + said + [" ".join(f[1:]) for f in unlisted]:
        print("  " + line)
    for line in unread:
        print("  could not read " + line)
    if unread:
        print("ROUTINE-STATUS: attention Storage Upkeep could not read %d things: %s" % (len(unread), "; ".join(unread)[:500]))
    else:
        print("ROUTINE-STATUS: ok %d databases counted, %d faults" % (len(totals), sum(totals.values())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
