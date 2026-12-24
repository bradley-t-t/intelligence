"""Compares the reasons routines give: which are one complaint, which are new, and the key each
standing problem is held under."""
import re

# A number inside a reason (hours, a ticket, a date) changes between runs while the complaint
# stays the same, so it is ignored when comparing.
COUNTER = re.compile(r"\d+(?:[.,:]\d+)*")


# A findings list's two wordings (how many are new, how many still stand) are one complaint: keyed
# apart, each flip closed the ticket, filed it again and started the owner's three sends over.
STANDING = re.compile(r"^\d+ (?:new|still open, none new\b[^:]*):")
# The "new" wording of the same complaint: the run found a way in that was not there before. It
# is sent even past the hold and the cap, since telling the owner the same day is the point.
FRESH = re.compile(r"^\d+ new:")


def fresh_findings(reason):
    """True when the reason reports findings this run opened, not only ones still standing."""
    return bool(FRESH.match(" ".join(str(reason or "").lower().split())))


def issue_key(reason):
    """A reason with its counters taken out: what makes two of them one issue. A routine's
    findings are one issue however many of them are new this morning."""
    text = " ".join(str(reason or "").lower().split())
    # Which wording a run uses flips as one finding appears or is cleared while the rest stay
    # unaccepted.
    return "findings new or still open" if STANDING.match(text) else COUNTER.sub("#", text)


def told_already(known, reason):
    """Whether the complaint last sent accounts for every failure this run's reason names.

    A reason that joins several failures with `;` loses and regains a clause as one of them
    clears while the rest stand, and `issue_key` keys every flip apart from the last. Each flip
    read as a new complaint and started the owner's three sends over, so disk-upkeep mailed him
    about a host that had been unreachable for a month, and dispatched a repair for it, every
    time an unrelated clause beside it came or went. Only a failure the last complaint does not
    name is new.

    Only a complaint that was already carrying several failures is read this way. A routine that
    reports one failure at a time keeps the exact key it has always had: `alike` is a word-overlap
    test, and reaching for it on every routine's single complaint would hide a genuinely different
    failure that happened to share half its words."""
    mine, theirs = complaints(reason), complaints(known)
    if len(theirs) < 2 or not mine:
        return False
    return all(any(alike(part, other) for other in theirs) for part in mine)


# Filler words that change between rewordings of one finding. Dropping them leaves the nouns
# that say which complaint it is.
FILLER = frozenset("""
    a an and are as at be because been before but by can cannot could did do
    does every for from had has have how in into is it its of on once only or
    other over same so still than that the their them then there these this to
    under until up was were what when where whether which while who why will
    with without would yet you your about after again against all also any both
    each few more most no nor not now some such one two
""".split())


def flattened(text):
    """A reason with everything a model varies between mornings taken out."""
    words = "".join(
        c if c.isalnum() or c.isspace() else " " for c in text).lower().split()
    # Numbers and two-letter words change between mornings while the finding doesn't,
    # so they carry no weight.
    return {word for word in words
            if len(word) > 2 and not word.isdigit() and word not in FILLER}


# Two reasons are one complaint when half the shorter one's words are in the other, and at least
# four words are shared. Past repeats scored 0.54 or more; different findings stayed under 0.35.
SAME_COMPLAINT = 0.5
SAME_COMPLAINT_WORDS = 4


def alike(one, other):
    """Whether two reasons are the same complaint reworded. It compares which words they share,
    because a finding is reworded each morning and exact text would miss the repeat."""
    first, second = flattened(one), flattened(other)
    if not first or not second:
        return False
    if first == second:
        return True
    shared = first & second
    if len(shared) < SAME_COMPLAINT_WORDS:
        return False
    return len(shared) / min(len(first), len(second)) >= SAME_COMPLAINT


def complaints(reason):
    """The failures one reason carries: a wrapper like business-reports joins its steps' attention
    lines with `;`, so one reason can report two unrelated failures, each its own complaint."""
    return [part.strip() for part in re.split(r";|\n", reason or "") if part.strip()]


def covered(reason, known):
    """Whether `known` already accounts for every failure in `reason`. A failure `known` does not
    name is new even beside an old one; otherwise it stays hidden behind the old one."""
    mine, theirs = complaints(reason), complaints(known)
    if len(mine) <= 1 or not theirs:
        return alike(reason, known)
    return all(any(alike(part, other) for other in theirs) for part in mine)


def same_complaint(one, other):
    """Whether two reasons name the same failures, each one's parts accounted for by the other.
    `covered` alone reads a reason carrying a failure beside a known one as that known one."""
    # One way is right for "have I already been told about everything in this?", wrong for "is this
    # the same finding?"; asking it both ways is the second question.
    return covered(one, other) and covered(other, one)


# Findings joined with "; " are keyed per clause, so a clause coming or going mints no new ticket.
CLAUSE = re.compile(r";\s+")


def problem_clauses(reason):
    """The problem key of each "; " clause of a reason, in the order they are said. A reason with
    no "; " in it is one clause, so this is always at least one key."""
    keys = [issue_key(part)[:200] for part in CLAUSE.split(str(reason or "")) if part.strip()]
    return keys or [issue_key(reason)[:200]]


def problem_key(reason):
    """Which standing problem a reason is, as the key its record is held under: the key of its
    first clause, so a second clause arriving or clearing leaves the record where it is."""
    # issue_key already drops the counters, so one problem keeps its key while its numbers move.
    return problem_clauses(reason)[0]


# The most clauses one ticket's record carries. A ticket keeps every problem it was told about, so
# a routine that names something new each run would otherwise grow its record without end.
TICKET_CLAUSES_KEEP = 12


def same_clause(one, other):
    """Whether two "; " clauses name one problem: the same key, counters aside, or reworded."""
    return issue_key(one)[:200] == issue_key(other)[:200] or alike(one, other)


def merged_reason(held, reason):
    """A ticket's record reason with every clause of `reason` it does not already carry added,
    first clause kept first so the record stays under its key. A ticket stays open while the status
    still names any problem it was opened or commented with, so each one has to be on its record."""
    kept = [part.strip() for part in CLAUSE.split(str(held or "")) if part.strip()]
    for part in CLAUSE.split(str(reason or "")):
        part = part.strip()
        if part and not any(same_clause(part, other) for other in kept):
            kept.append(part)
    if len(kept) > TICKET_CLAUSES_KEEP:
        kept = kept[:1] + kept[1 - TICKET_CLAUSES_KEEP:]
    return "; ".join(kept)
