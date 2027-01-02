"""Reads one part of a long text and writes checked notes on it."""

import time

from LocustModelService import USED, ask_model
from LocustQuoteService import ASK_TRIES, NOTHING, denial_why, denied, settled
from LocustTaskService import a_place

PART_CHARS, PART_LINES, LINE_MAX, PARTS_MAX = 24000, 1500, 1800, 12      # the model reads one in about two minutes
ASK_S = 570          # an ask ends inside the Bash call's 600 seconds; the read hook gives it --within to end inside its own
UNTIL = [time.time() + ASK_S]


def within(seconds):
    """The caller's time: every part that cannot finish by then gives its text back instead of being cut midway."""
    UNTIL[0] = time.time() + max(60, float(seconds) - 15)


def need(text):
    """Seconds one try of this text takes at most: reading at about 60 tokens a second, then up to 900 notes tokens
    at about 5 a second."""
    return 180 + len(text) / 200
ASK = """Above is %s. What the reader wants from it:

%s

Reply with the notes and nothing else, for a reader who has not seen the text. Begin with the answer itself: no
heading, no plan, no remarks about the question or how you will answer it.
- First the answer, in one to five short plain sentences. Name exact ids, files, numbers and times.
- Then the evidence: the one to four lines of the text that prove it, each copied exactly after "> ". For a long line
  copy only the part that matters.
- Say only what the text says. Never guess a cause it does not state.
- If nothing in the text helps answer the question, reply with only: %s"""
MORE = """"%s" alone is not notes. Say what the text is and the facts in it that the reader asked for, in one to five
plain sentences that name the exact ids, files, numbers and times, then the evidence lines."""


def read_part(run, task, model, stop):
    """One worker on one part. It is handed the text, so it needs no tools, and its quotes are checked here."""
    i, began, why = task["id"], time.time(), ""
    if model.in_use:
        return
    text = (run.dir / "text" / (i + ".txt")).read_text(encoding="utf-8")
    brief = ASK % (task["what"], run.plan["goal"], NOTHING)
    if run.state[i].get("note"):
        brief += "\n\nAn earlier answer missed something. What to look for:\n" + run.state[i]["note"]
    messages, halved = [{"role": "user", "content": text + "\n\n----\n" + brief}], False
    notes = ""
    # one place for every try of the part: a part let go between tries queued again behind the other reads and
    # failed "not started" with its first answer already paid for (2026-12-26, ticket 10254)
    with a_place(UNTIL[0] - need(text), holds=need(text)) as got:
        if stop.is_set():
            return
        if not got:
            # never handed to the model, so the part stays open like a read the busy model turns away,
            # and it is not counted as a read cut short
            run.save(i, status="open", seconds=round(time.time() - began),
                     why="not started: the model was reading other text until too late to finish this in the caller's time")
            return
        for attempt in range(ASK_TRIES):
            if attempt and UNTIL[0] - time.time() < need(text):
                why = "stopped before another try: the caller's time was nearly up. " + why
                break
            try:
                notes, read, wrote = ask_model(model, messages, UNTIL[0] - time.time())
            except (OSError, ValueError) as e:
                why = "the model did not answer: %s" % e
                if stop.is_set():
                    why = "stopped before the model finished: the caller ran out of time"
                    break
                if not model.ready():
                    if model.in_use:      # the part stays open, so it is not counted as a read cut short
                        run.save(i, status="open", seconds=round(time.time() - began), why=USED)
                        return
                    break
                if len(text) > 2000:      # a full part that did not come back is tried once more with its first half
                    text = text[:len(text) // 2]
                    messages = [{"role": "user", "content": text + "\n\n----\n" + brief}]
                    halved = True
                continue
            was = run.state[i]
            run.save(i, tries=was["tries"] + 1, tokens_in=was.get("tokens_in", 0) + read, tokens_out=was.get("tokens_out", 0) + wrote)
            notes, real = settled(notes, text)
            found = denied(notes, text)
            last = attempt == ASK_TRIES - 1 or UNTIL[0] - time.time() < need(text)   # no time for a round of fixes
            said = thin(notes)
            if said is not None:      # a bare "no" or "yes" for notes is no answer (2026-12-25, ticket 10112)
                why = ('Your answer is only "%s". Begin with the answer in one to five plain sentences that name the exact '
                       'ids, files, numbers and times the text holds, then the evidence lines.' % said)
                if last:
                    break
                # asked again fresh: shown its own bare "no", the model repeated it every time (2026-12-26, ticket 10254)
                messages = [{"role": "user", "content": text + "\n\n----\n" + brief + "\n\n" + MORE % said}]
                continue
            if found and not last:
                why = denial_why(found)
                messages = messages[:1] + [{"role": "assistant", "content": notes or "(nothing)"},
                                           {"role": "user", "content": why + "\n\nReply with the whole corrected notes and nothing else."}]
                continue
            if found:
                notes += "\n\n(%s\nSo trust this less.)" % denial_why(found)
            if real or notes.strip("*`. ") == NOTHING:
                if halved:
                    notes += "\n\n(Only the first half of this part was read; the second half went unread.)"
                (run.dir / "results").mkdir(exist_ok=True)
                (run.dir / "results" / (i + ".md")).write_text(notes + "\n", encoding="utf-8")
                run.save(i, status="passed", files=[], seconds=round(time.time() - began), why="")
                return
            why = 'It gave no evidence that is in the text. Add lines starting with "> ", each copied exactly from the text.'
            if last:
                break
            messages = messages[:1] + [{"role": "assistant", "content": notes or "(nothing)"},
                                       {"role": "user", "content": why + "\n\nReply with the whole corrected notes and nothing else."}]
    if notes:      # what the model last said, so a read that failed can be looked at afterwards
        (run.dir / "results").mkdir(exist_ok=True)
        (run.dir / "results" / (i + ".failed.md")).write_text(notes + "\n", encoding="utf-8")
    run.save(i, status="failed", why=why[-1500:], seconds=round(time.time() - began))


def thin(notes):
    """The answer's own words when they are too few to be notes (under four words outside the quotes), else None."""
    if notes.strip("*`. ") == NOTHING:
        return None
    words = " ".join(x for x in notes.splitlines() if x.strip() and not x.startswith((">", "("))).split()
    return " ".join(words) if len(words) < 4 else None


def parts_of(sources):
    """Long text cut into pieces one worker can read whole: (where it is from, the piece)."""
    for label, text in sources:
        piece, size, first = [], 0, 1
        for n, whole in enumerate(text.splitlines(), 1):
            for i in range(0, max(len(whole), 1), LINE_MAX):
                line = whole[i:i + LINE_MAX]
                if piece and (size + len(line) + 1 > PART_CHARS or len(piece) >= PART_LINES):
                    yield "%s from line %d" % (label, first), "\n".join(piece)
                    piece, size, first = [], 0, n
                piece.append(line)
                size += len(line) + 1
        if piece:
            yield (label if first == 1 else "%s from line %d" % (label, first)), "\n".join(piece)
