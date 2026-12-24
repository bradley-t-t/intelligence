"""Keeps each routine's open tickets in `<routine>.ticket.json` and the closed ones in
ticket-history.jsonl."""
import contextlib
import datetime
import fcntl
import json
import os
import time

from RoutineDeliverComplaintUtility import covered, merged_reason, problem_clauses, problem_key

# The most lines kept in ~/routine-logs/ticket-history.jsonl, one per close.
HISTORY_KEEP = 500


def ticket_state(state_dir, routine):
    return state_dir / ("%s.ticket.json" % routine)


def record_at(kept):
    """When a record was last written, as a number, or 0 where it does not say."""
    try:
        return float((kept or {}).get("at") or 0)
    except (TypeError, ValueError):
        return 0.0


def stored_ticket_records(state_dir, routine):
    """Every record in `<routine>.ticket.json`, under the key it was written under."""
    try:
        found = json.loads(ticket_state(state_dir, routine).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    held = found.get("problems")
    if isinstance(held, dict):
        return {str(key): kept for key, kept in held.items()
                if isinstance(kept, dict) and kept.get("ticket")}
    # The older single-ticket shape is read as one record under its own problem's key, so a ticket
    # filed before this keeps its comments and its close.
    return {problem_key(found.get("reason")): found} if found.get("ticket") else {}


def merged_records(records):
    """`(records, duplicates)`: the records keyed by the problem each one's own reason keys to now,
    and `(stored key, older, newer)` for every pair that lands on one key. A record written under
    an older spelling of its key is read back under the key its reason gives it today, so a change
    to how reasons are keyed leaves one standing problem holding one ticket rather than two."""
    kept, stored, duplicates = {}, {}, []
    for key, held in sorted(records.items(), key=lambda pair: record_at(pair[1])):
        reason = held.get("reason")
        # A record with no reason cannot be re-keyed, so it stays where it was written.
        now = problem_key(reason) if reason else key
        standing = kept.get(now)
        kept[now], was = held, stored.get(now)
        stored[now] = key
        if standing is None:
            continue
        # Two records for one problem: the newest is the live ticket and the older one is a
        # duplicate of it, so it is closed rather than left open and tracked by nothing. The
        # older record's own stored key goes with it, which is where it belongs if it stays.
        if held.get("ticket") != standing.get("ticket"):
            duplicates.append((was, standing, held))
    return kept, duplicates


def ticket_records(state_dir, routine):
    """Every ticket the routine has open, as problem key -> record. Two standing problems at once
    each keep their own ticket, so neither is left tracked by nothing, and two records for one
    problem read as the newest of them."""
    return merged_records(stored_ticket_records(state_dir, routine))[0]


@contextlib.contextmanager
def records_held(state_dir, routine):
    """Hold the routine's records for one read, change and write. Never call GitHub inside it:
    `<routine>.ticket.lock` is the one held over that, and it is always taken first."""
    lock = os.open(state_dir / ("%s.records.lock" % routine), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield lock
    finally:
        os.close(lock)


def write_ticket_records(state_dir, routine, records, lock):
    """Write `<routine>.ticket.json` by rename, so no reader sees half a file. No records left
    leaves no file. `lock` is the one records_held gave, and it keeps the time of this write, by
    which the review's guard tells a delivery's change from the review's own."""
    os.pwrite(lock, b"%.6f" % time.time(), 0)
    path = ticket_state(state_dir, routine)
    if not records:
        path.unlink(missing_ok=True)
        return
    spare = path.with_name(path.name + ".tmp")
    spare.write_text(json.dumps({"problems": records}))
    os.replace(spare, path)


def write_ticket_state(state_dir, routine, kept, gone=(), wider=None):
    """Put one problem's record back, leaving the routine's other problems where they are. A field
    another run added to the same ticket meanwhile stays, unless `gone` names it. A `kept` with no
    `reason` field only marks a standing record, and is dropped when the ticket has none.
    The clauses of `wider` are added to the reason the record has now."""
    with records_held(state_dir, routine) as lock:
        records = ticket_records(state_dir, routine)
        number = kept.get("ticket")
        standing = next((held for held in records.values()
                         if number and held.get("ticket") == number), {})
        if not standing and "reason" not in kept:
            return
        kept = {**{field: held for field, held in standing.items() if field not in gone}, **kept}
        if wider:
            kept["reason"] = merged_reason(kept.get("reason"), wider)
        key = problem_key(kept.get("reason")) if kept.get("reason") else next(
            (k for k, held in records.items() if number and held.get("ticket") == number), "")
        # The key follows the record's own reason and any other entry naming the same ticket goes, so a
        # record that gains a reason or is reworded moves rather than doubling.
        records = {k: held for k, held in records.items()
                   if k != key and not (number and held.get("ticket") == number)}
        records[key] = kept
        write_ticket_records(state_dir, routine, records, lock)


def forget_ticket(state_dir, routine, number):
    """Drop the record for one ticket, leaving the routine's other problems theirs."""
    with records_held(state_dir, routine) as lock:
        records = ticket_records(state_dir, routine)
        left = {key: kept for key, kept in records.items() if kept.get("ticket") != number}
        if len(left) != len(records):
            write_ticket_records(state_dir, routine, left, lock)


def remember_close(state_dir, routine, number, kept):
    """Add a line to ticket-history.jsonl for a closed ticket, where the nightly review reads how
    often a repair did not hold. Only the newest HISTORY_KEEP lines are kept."""
    now = datetime.datetime.now(datetime.timezone.utc)
    line = json.dumps({
        "closed_at": now.isoformat(timespec="seconds"), "routine": routine,
        "ticket": number, "reopened": int(kept.get("reopened") or 0)}) + "\n"
    path = state_dir / "ticket-history.jsonl"
    try:
        lock = os.open(state_dir / "ticket-history.jsonl.lock", os.O_WRONLY | os.O_CREAT, 0o644)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                # A line a full disk or a power loss cut short has no line break, and would swallow this one.
                size = os.fstat(fd).st_size
                if size and os.pread(fd, 1, size - 1) != b"\n":
                    line = "\n" + line
                os.write(fd, line.encode())
            finally:
                os.close(fd)
            lines = path.read_text().splitlines(keepends=True)
            if len(lines) > HISTORY_KEEP:
                spare = path.with_name(path.name + ".tmp")
                spare.write_text("".join(lines[-HISTORY_KEEP:]))
                os.replace(spare, path)
        finally:
            os.close(lock)
    except OSError as err:
        print("ticket history not written: %s" % err)


def ticket_record(state_dir, routine, reason=None, number=None):
    """One of the routine's records: the one naming `number`, else the one for `reason`'s problem,
    else empty. With neither given, the only record of a routine that has exactly one."""
    records = ticket_records(state_dir, routine)
    if number:
        return next((kept for kept in records.values() if kept.get("ticket") == number), {})
    if reason is not None:
        # Any clause, not only the first: joined findings come in whatever order they were found.
        for key in problem_clauses(reason):
            kept = records.get(key)
            if kept:
                return kept
        # A reason reworded between runs keeps its record, since the same complaint is read by its
        # words (`alike`) and not only by its key.
        for held in records.values():
            if covered(reason, held.get("reason") or ""):
                return held
        # A record with no stored reason is an old one and covers whatever it was filed for;
        # reading it as covering nothing would file a second ticket for a problem that has one.
        return next((held for held in records.values() if not held.get("reason")), {})
    # So a caller that knows nothing of the problem still reads it.
    return next(iter(records.values())) if len(records) == 1 else {}
