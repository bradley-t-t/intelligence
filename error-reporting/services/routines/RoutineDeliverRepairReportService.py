"""Reports what a repair turn did, on its ticket and, when it could not finish, by email."""
import json
import sys
import time
from pathlib import Path

from RoutineDeliverComplaintUtility import same_complaint
from RoutineDeliverConfig import RECIPIENT, TAIL
from RoutineDeliverMailService import alarm, deliver
from RoutineDeliverProseUtility import FENCE, items, named, plain, prose, sentence, spelled
from RoutineDeliverRepairQueueService import release_slot
from RoutineDeliverRepairRecordService import HANDED_BACK_KEEP, fixes, hand_backs, overdue
from RoutineDeliverTicketCloseService import await_clean_run
from RoutineDeliverTicketFilingService import folded_log
from RoutineDeliverTicketQueueService import note_ticket
from RoutineDeliverVerdictService import REPAIR_HEADS, REPAIR_LINE, continued


def ticket_note(sections, reason, line, minutes, open_repair, tail=None):
    """The repair's report as a ticket comment: the technical record the email leaves out, with
    the log names and the rest of the log."""
    out = []
    if sections.get("HEADLINE"):
        out.append("**%s**" % plain(" ".join(sections["HEADLINE"].split())))
    out.append("**What is wrong**\n\n%s"
               % (sections.get("WHAT IS WRONG") or sentence(reason)))
    for name, heading in (("WHAT TO DO", "What to do"),
                          ("WHAT WAS DONE", "What was done"),
                          ("DETAILS", "Details")):
        if sections.get(name):
            out.append("**%s**\n\n%s" % (heading, sections[name]))
    out.append("%s The repair ran for %s minute%s. Logs: `%s` for the run, `%s` "
               "for the repair."
               % (sentence(line), spelled(minutes),
                  "" if minutes == 1 else "s",
                  open_repair.get("log", ""), open_repair.get("repair_log", "")))
    return "\n\n".join(out) + folded_log("The rest of the repair log", tail)


def repair_sections(text):
    """The sections a repair turn prints. A later copy wins, since an agent that revises a section
    means the second one."""
    found = {}
    heads = list(REPAIR_HEADS.finditer(text))
    for index, head in enumerate(heads):
        name = head.group(1).upper()
        if name == "REPAIR-STATUS":
            continue
        end = heads[index + 1].start() if index + 1 < len(heads) else len(text)
        body = text[head.end():end].strip()
        if body:
            found[name] = body
    return found


def unrepeated(text, sections):
    """The part of a repair log worth pasting under the report: everything above the report
    itself, which the reader has already seen."""
    if not text:
        return None
    head = REPAIR_HEADS.search(text)
    kept = (text[:head.start()] if head and sections else text).strip()
    while kept.splitlines() and FENCE.match(kept.splitlines()[-1]):
        kept = "\n".join(kept.splitlines()[:-1]).strip()
    return kept[-TAIL:] if kept else None


def report(argv):
    """Say what the repair turn did; the runner calls it once, at the end. The runner's exit
    decides first: a turn stopped at its limit fixed nothing, whatever it said."""
    if len(argv) != 2:
        sys.exit("usage: routine-deliver.py --report <pending> <exit>")
    path, status = Path(argv[0]), int(argv[1])
    try:
        open_repair = json.loads(path.read_text())
    except (OSError, ValueError) as err:
        sys.exit("no pending repair at %s: %s" % (path, err))

    routine = open_repair.get("routine", "routine")
    reason = open_repair.get("reason", "")
    repair_log = path.parent / open_repair.get("repair_log", "")
    text = repair_log.read_text(errors="ignore") if repair_log.is_file() else ""

    found = list(REPAIR_LINE.finditer(text))
    # What the note says when the agent never got to write one. Each says why
    # the owner is hearing about it, since the problem itself comes first.
    if status == 124:
        fixed, line = False, ("the automatic fix ran out of time before it "
                              "finished, so this one needs you")
    elif status != 0:
        fixed, line = False, ("the automatic fix crashed before it finished, "
                              "so this one needs you")
    elif not found:
        fixed, line = False, ("the automatic fix stopped without saying "
                              "whether it worked, so this one needs you")
    else:
        last = found[-1]
        fixed = last.group(1).lower() == "fixed"
        line = continued(text, last.end()) or (
            "the automatic fix said it was fixed" if fixed
            else "the automatic fix couldn't solve this one, so it needs you")

    minutes = max(1, round((time.time() - float(open_repair.get(
        "dispatched", time.time()))) / 60))
    sections = repair_sections(text)
    ticket = open_repair.get("ticket")
    rest = unrepeated(text, sections)
    account = ticket_note(sections, reason, line, minutes, open_repair, rest)

    if fixed:
        # A fixed repair sends no email: the ticket carries the report and stays open until the
        # next clean run (`--clean`), since the owner has nothing to do.
        await_clean_run(ticket, "Fixed by the repair agent. This stays open "
                                "until the next clean run of the routine "
                                "closes it.\n\n%s" % account,
                        path.parent, routine, reason)
        sent = None
    else:
        note_ticket(ticket, "The repair agent could not finish this one.\n\n%s"
                            % account)
        # The agent's own sections make the alarm when it wrote them; otherwise the alarm names
        # the routine's problem and why it reached the owner.
        footer = ["The automatic fix worked on this for %s minute%s but "
                  "couldn't finish it." % (spelled(minutes),
                                           "" if minutes == 1 else "s")]
        if found and status == 0 and sections.get("WHAT TO DO"):
            message = alarm(
                plain(" ".join((sections.get("HEADLINE")
                                or sentence(line)).split())).rstrip("."),
                prose(sections.get("WHAT IS WRONG") or sentence(reason)),
                items(sections["WHAT TO DO"]),
                items(sections.get("WHAT WAS DONE", "")),
                footer)
        else:
            message = alarm(
                sentence(reason).rstrip("."),
                ["%s reported this, and %s." % (sentence(named(routine)).rstrip("."),
                                                line)],
                ["Look into it when you can. The problem is still there until "
                 "someone does."])
        sent = deliver(routine, message)

    # A fixed complaint drops only its own hold. Match by `same_complaint`, not `alike`: `alike`
    # scores the whole line, so fixing one clause would drop holds on clauses still with the owner.
    tried = path.parent / ("%s.tried.json" % routine)
    mends = path.parent / ("%s.fixed.json" % routine)
    if fixed or (found and status == 0):
        kept = [entry for entry in hand_backs(tried)
                if not same_complaint(entry.get("reason", ""), reason)]
        # A complaint a repair has just answered, either way, is no longer waiting on an older
        # fix of itself: the fresh verdict replaces it.
        standing = [entry for entry in fixes(mends)
                    if not same_complaint(entry.get("reason", ""), reason)]
        if fixed:
            (path.parent / ("%s.deliver.json" % routine)).unlink(missing_ok=True)
            # What `mended` reads: until the routine says otherwise, or FIXED_WAIT_HOURS passes,
            # this complaint is one already-mended cause rather than a new failure every run.
            standing.append(
                {"routine": routine, "reason": reason, "line": line,
                 "repair_log": open_repair.get("repair_log", ""),
                 "ticket": ticket, "at": time.time()})
        else:
            # Only a turn whose own verdict was "this is the owner's" holds off the next
            # dispatch.
            kept.append(
                {"routine": routine, "reason": reason, "line": line,
                 "repair_log": open_repair.get("repair_log", ""),
                 "at": time.time()})
        if kept:
            tried.write_text(json.dumps(kept[-HANDED_BACK_KEEP:]))
        else:
            tried.unlink(missing_ok=True)
        if standing:
            mends.write_text(json.dumps(standing[-HANDED_BACK_KEEP:]))
        else:
            mends.unlink(missing_ok=True)
    release_slot(path, open_repair)
    if fixed:
        print("quiet: fixed, and the ticket carries it: %s" % line)
    else:
        print("delivered %s to %s: not fixed: %s" % (sent, RECIPIENT, line))
    return 0


def sweep(state_dir):
    """Email about a repair that never reported, and clear it. Reaching this means the runner itself
    died (a reboot, a kill), so the owner still hears within the hour."""
    for path, open_repair in overdue(state_dir):
        routine = open_repair.get("routine") or path.name.split(".")[0]
        reason = open_repair.get("reason", "an attention case with no record left")
        repair_log = path.parent / open_repair.get("repair_log", "")
        text = repair_log.read_text(errors="ignore") if repair_log.is_file() else ""
        ticket = open_repair.get("ticket")
        rest = unrepeated(text, repair_sections(text))
        note_ticket(ticket, "The repair agent was dispatched for this and never "
                            "reported back, so nothing is known about what it "
                            "did. Its log, if it wrote one, is `%s`.%s"
                            % (open_repair.get("repair_log", ""),
                               folded_log("What it printed before it went "
                                          "quiet", rest)))
        started = time.strftime("%-I:%M %p", time.localtime(
            float(open_repair.get("dispatched", time.time()))))
        sent = deliver(routine, alarm(
            sentence(reason).rstrip("."),
            ["The automatic fix started on this at %s and never finished, so "
             "nobody knows what it did or whether the problem is still there."
             % started],
            ["Check whether the problem is still there, and fix it if it is."]))
        release_slot(path, open_repair)
        print("delivered %s to %s: the repair for %s never reported back"
              % (sent, RECIPIENT, routine))
    return 0
