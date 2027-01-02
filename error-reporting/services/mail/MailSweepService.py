#!/usr/bin/env python3
"""iCloud Mail Sweep: keeps junk out of the owner's iCloud mail, straight on Apple's mail server.
Cron starts a pass on the Pi every 15 minutes. A pass holds the line to the server until the next is due,
and the server says when mail arrives, so junk is gone seconds after it lands.
Junk goes to Deleted Messages, unread or not: what is in the Junk mailbox, and each new inbox message a
bare model turn calls junk from its sender, its subject and its first words. That turn has no tools and saves no session.
Mail the provider filed in Junk is looked at once before it goes: when Apple proved the sender's domain and the model
calls it a real notice, such as a bill, it moves to the inbox unread, where the junk call still has its say. A new
message from a sender in the profile's mail.always_delete goes first, without asking the model, and once a
pass every message from such a sender still in the inbox goes too, however long ago it arrived or was
sorted, unless the owner put it back. Once a pass, read messages in the inbox move to Archive. iCloud erases Deleted Messages after a while.
Everything in Deleted Messages, whoever put it there, is marked read, and each message is looked at once: the
sender of obvious spam is blocked, so later mail from that address is deleted without asking the model.
Apple's mail server has no block of its own to set, so the list is kept here. An address the owner has mail from
in Archive or has written to is never blocked, and putting a message back in the inbox unblocks its sender.
A message the owner puts back in the inbox is made unread and stays there, and one moved to Junk or put back is shown to
the model as an example. The server has no MOVE, so each message is copied, and its original is erased only
once the server has named the copy it made. Only counts are printed, never a sender or a subject.
Usage: MailSweepService.py [--check]; --check looks once, counts what is waiting and moves nothing.
ICLOUD_MAIL_PASSWORD holds the app-specific password, which with-credential.py reads from the vault."""
import email
import email.errors
import email.header
import email.utils
import hashlib
import imaplib
import json
import os
import re
import select
import signal
import sys
import time

sys.path.insert(0, os.path.expanduser("~/lib"))
import owner_config  # noqa: E402  the owner's names and settings

from MailJudgeService import Refused, Undecided, judge, judge_real, judge_spam, said  # noqa: E402

HOST = "imap.mail.me.com"
USER = owner_config.get("mail.icloud", "")
STATE = os.path.expanduser("~/icloud-mail/state.json")
SKIP_EXIT = 75
SOCKET_SECONDS = 60
# The mailboxes are looked at again after this long without a word, since the server does not report
# what lands in Junk.
QUIET_SECONDS = 20
# Short of the 15 minutes between cron's starts, so a pass is over when the next begins.
PASS_SECONDS = 860
# Sign-ins a pass may use up on dropped lines before it leaves the rest to the next one.
SIGN_INS = 5
# One refused or dropped pass is retried by the next. A fault that lasts this long is reported.
FAULT_SECONDS = 3600
BATCH = 100
# How many deleted message ids, put-back message ids and of the owner's corrections are kept.
DELETED_KEPT, KEPT_KEPT, EXAMPLES_KEPT = 1000, 1000, 40
# How many blocked addresses are kept. The one that has gone longest without writing leaves first.
BLOCKED_KEPT = 2000
TRASH, SENT = '"Deleted Messages"', '"Sent Messages"'
# An address outside this shape is never searched for or blocked.
ADDRESS = re.compile(r"[a-z0-9.!#$&'*+/=?^_`{|}~-]+@[a-z0-9.-]+")
FIELDS = ("(UID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT MESSAGE-ID LIST-UNSUBSCRIBE X-APPLE-MOVETOFOLDER "
          "AUTHENTICATION-RESULTS)])")


class Stopped(Exception):
    """The machine is shutting down, so the pass ends where it is."""


FAULTS = (OSError, imaplib.IMAP4.error, Refused, ValueError)


def asked(what, answer):
    kind, data = answer
    if kind != "OK":
        raise Refused("%s was refused: %s" % (what, str(data)[:160]))
    return data


def waiting(mail, wanted):
    data = asked("search", mail.uid("SEARCH", None, wanted))
    return [int(uid) for uid in (data[0] or b"").split()]


def expand(numbers):
    """The numbers in an IMAP set such as 4:6,9, in its order."""
    out = []
    for part in numbers.split(","):
        first, _, last = part.partition(":")
        first, last = int(first), int(last or first)
        out += range(first, last + 1) if first <= last else range(first, last - 1, -1)
    return out


def move_batch(mail, uids, target):
    """Move these messages and return how many went. Only those the server named a copy of are erased."""
    mail.response("COPYUID")
    listed = ",".join(map(str, uids))
    asked("copy", mail.uid("COPY", listed, target))
    receipt = mail.response("COPYUID")[1][-1]
    if not receipt:
        raise Refused("the server named no copies, so nothing was erased")
    _, sources, copies = receipt.decode().split()
    sources, copies = expand(sources), expand(copies)
    if len(sources) != len(copies) or not set(sources) <= set(uids):
        raise Refused("the server's list of copies does not match, so nothing was erased")
    copied = ",".join(map(str, sources))
    asked("mark", mail.uid("STORE", copied, "+FLAGS.SILENT", r"(\Deleted)"))
    asked("erase", mail.uid("EXPUNGE", copied))
    return len(sources)


def move(mail, uids, target):
    return sum(move_batch(mail, uids[at:at + BATCH], target) for at in range(0, len(uids), BATCH))


def plain(value):
    try:
        value = str(email.header.make_header(email.header.decode_header(value or "")))
    except (LookupError, UnicodeError, ValueError, email.errors.MessageError):
        value = str(value)
    return " ".join(value.split())


def openings(mail, uids):
    """{uid: the first words of the message, as the server previews it}, leaving it unread."""
    out = {}
    for at in range(0, len(uids), BATCH):
        listed = ",".join(map(str, uids[at:at + BATCH]))
        for part in asked("previews", mail.uid("FETCH", listed, "(UID PREVIEW)")):
            said_of, text = part if isinstance(part, tuple) else (part or b"", b"")
            uid = re.search(rb"UID (\d+)", said_of)
            # A short preview comes inside the line, in quotes.
            quoted = re.search(rb'PREVIEW "((?:[^"\\]|\\.)*)"', said_of)
            if uid:
                text = text or (quoted.group(1) if quoted else b"")
                out[int(uid.group(1))] = " ".join(text.decode("utf-8", "replace").split())[:300]
    return out


def proved(found):
    """Whether Apple proved that the message comes from the domain its sender shows. Apple writes its result
    above any a sender put in, so only the first one under its name counts."""
    for line in found.get_all("Authentication-Results") or []:
        checker, _, result = str(line).partition(";")
        if checker.strip().casefold() == "dmarc.icloud.com":
            return bool(re.search(r"\bdmarc=pass\b", result))
    return False


def headers(mail, uids):
    """{uid: what the model and the memory need to know of the message}, leaving it unread."""
    out, first = {}, openings(mail, uids)
    for at in range(0, len(uids), BATCH):
        listed = ",".join(map(str, uids[at:at + BATCH]))
        for part in asked("headers", mail.uid("FETCH", listed, FIELDS)):
            if not isinstance(part, tuple):
                continue
            words = part[0].decode().replace("(", " ").split()
            found = email.message_from_bytes(part[1])
            name, address = email.utils.parseaddr(plain(found["From"]))
            key = str(found["Message-ID"] or "").strip().encode("utf-8", "replace") or part[1]
            uid = int(words[words.index("UID") + 1])
            out[uid] = {
                "sender": "%s <%s>" % (name, address),
                # Read before decoding, so a display name that holds an address is never taken for the sender's.
                "address": email.utils.parseaddr(str(found["From"] or ""))[1].casefold(),
                "from": ("%s <%s>" % (name, address))[:120], "subject": plain(found["Subject"])[:200],
                "opening": first.get(uid, ""), "proved": proved(found),
                "bulk": bool(found["List-Unsubscribe"]), "delivered": plain(found["X-Apple-MoveToFolder"]),
                "key": hashlib.sha256(key).hexdigest()[:20]}
    return out


def blocked(row, state):
    """Whether the sender is blocked, or its name or address holds a word the owner always wants deleted."""
    if row["address"] in state["blocked"]:
        return True
    words = [str(word).strip().casefold() for word in owner_config.get("mail.always_delete", [])]
    return any(word and word in row["sender"].casefold() for word in words)


def load():
    try:
        with open(STATE) as handle:
            found = json.load(handle)
    except (OSError, ValueError):
        found = {}
    # judged is the newest inbox message already sorted, in the numbering named by validity.
    # kept holds the ids of messages the owner put back, which no later look deletes again.
    # allowed holds the senders the owner took back out of the trash, which are never blocked again.
    # rescued holds the ids of messages taken from Junk to the inbox, so one the owner moves back stays junk.
    return dict({"judged": 0, "validity": "", "deleted": [], "kept": [], "called_junk": [], "put_back": [],
                 "trash_judged": 0, "trash_validity": "", "blocked": [], "allowed": [],
                 "rescued": [], "fault": None}, **found)


def save(state):
    state["deleted"] = state["deleted"][-DELETED_KEPT:]
    for name in ("kept", "rescued"):
        state[name] = state[name][-KEPT_KEPT:]
    for name in ("blocked", "allowed"):
        state[name] = state[name][-BLOCKED_KEPT:]
    for name in ("called_junk", "put_back"):
        state[name] = state[name][-EXAMPLES_KEPT:]
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".tmp", "w", opener=lambda path, flags: os.open(path, flags, 0o600)) as handle:
        json.dump(state, handle)
    os.replace(STATE + ".tmp", STATE)


def signed_in(password):
    if not password:
        raise Refused("the vault gave no iCloud mail password")
    mail = imaplib.IMAP4_SSL(HOST, 993, timeout=SOCKET_SECONDS)
    mail.login(USER, password)
    return mail


def closed(line):
    for mail in line:
        try:
            mail.logout()
        except (OSError, imaplib.IMAP4.error):
            pass


def until_mail(line, seconds):
    """Return when the server reports a change in either open mailbox, or after this long without one.
    This is IMAP's IDLE, which imaplib has no call for."""
    for mail in line:
        mail.send(b"WAIT IDLE\r\n")
        reply = mail.readline()
        while reply and not reply.startswith((b"+", b"WAIT")):
            reply = mail.readline()
        if not reply.startswith(b"+"):
            raise Refused("the server would not say when mail arrives")
    select.select([mail.sock for mail in line], [], [], max(0, seconds))
    for mail in line:
        mail.send(b"DONE\r\n")
        reply = mail.readline()
        while reply and not reply.startswith(b"WAIT"):
            reply = mail.readline()
        if not reply:
            raise Refused("the server closed the line")


class Pass:
    def __init__(self, state, check):
        self.state, self.check = state, check
        self.junk = self.promoted = self.archived = self.left = 0
        self.cleared = self.senders = self.rescued = 0
        self.filed = False

    def opened(self, mail, box):
        asked("opening " + box, mail.select(box, readonly=self.check))

    def junk_mailbox(self, mail):
        self.opened(mail, "Junk")
        due = waiting(mail, "UNDELETED")
        if self.check or not due:
            return len(due)
        state, found = self.state, headers(mail, due)
        # Apple or an earlier look put these in the inbox, so it was the owner who moved them to Junk.
        owners = [uid for uid in found if found[uid]["delivered"].upper() == "INBOX"
                  or found[uid]["key"] in state["rescued"]]
        state["called_junk"] += [said(found[uid]) for uid in owners]
        asking = [uid for uid in found if uid not in owners and found[uid]["proved"] and not blocked(found[uid], state)]
        # These go before the model is asked, so they go even when it gives no verdict.
        self.junk += move(mail, [uid for uid in due if uid not in asking], TRASH)
        save(state)
        asking = asking[:BATCH]
        real = [asking[at] for at in sorted(judge_real([found[uid] for uid in asking], state))]
        if real:
            asked("mark unread", mail.uid("STORE", ",".join(map(str, real)), "-FLAGS.SILENT", r"(\Seen)"))
            self.rescued += move(mail, real, "INBOX")
            state["rescued"] += [found[uid]["key"] for uid in real]
            save(state)
        self.junk += move(mail, [uid for uid in asking if uid not in real], TRASH)
        return len(set(due) & set(waiting(mail, "UNDELETED")))

    def discard(self, mail, uids, found):
        """Delete these inbox messages, remember them, and return how many are still there."""
        self.promoted += move(mail, uids, TRASH)
        self.state["deleted"] += [found[uid]["key"] for uid in uids]
        save(self.state)
        return len(set(uids) & set(waiting(mail, "UNDELETED")))

    def inbox(self, mail):
        """Sort what arrived since the last look, then, once a pass, archive what has been read."""
        self.opened(mail, "INBOX")
        state, left = self.state, 0
        validity = (mail.response("UIDVALIDITY")[1][-1] or b"").decode()
        if validity != state["validity"]:
            state["validity"], state["judged"] = validity, 0
        new = [uid for uid in waiting(mail, "UNDELETED") if uid > state["judged"]]
        if new:
            found = headers(mail, new)
            back = [uid for uid in found if found[uid]["key"] in state["deleted"]]
            unwanted = [uid for uid in found if uid not in back and blocked(found[uid], state)]
            # These go before the model is asked, so they go even when it gives no verdict.
            if unwanted and not self.check:
                left += self.discard(mail, unwanted, found)
            asking = [uid for uid in found if uid not in back and uid not in unwanted]
            verdict = judge([found[uid] for uid in asking], state)
            junk = [asking[at] for at in sorted(verdict)]
            if self.check:
                return len(junk) + len(unwanted)
            state["put_back"] += [said(found[uid]) for uid in back]
            returned = {found[uid]["key"] for uid in back}
            state["deleted"] = [key for key in state["deleted"] if key not in returned]
            state["kept"] += sorted(returned - set(state["kept"]))
            if back:
                asked("mark unread", mail.uid("STORE", ",".join(map(str, back)), "-FLAGS.SILENT", r"(\Seen)"))
            for address in {found[uid]["address"] for uid in back}:
                state["blocked"] = [held for held in state["blocked"] if held != address]
                state["allowed"] = [held for held in state["allowed"] if held != address] + [address]
            if junk:
                left += self.discard(mail, junk, found)
            if not left:
                state["judged"] = max(new)
            save(state)
        if not self.filed:
            # A sender listed after its mail was sorted, or mail the model kept once, is still swept.
            sorted_before = [uid for uid in waiting(mail, "UNDELETED") if uid <= state["judged"]]
            found = headers(mail, sorted_before) if sorted_before else {}
            listed = [uid for uid in found if blocked(found[uid], state) and found[uid]["key"] not in state["kept"]]
            if self.check:
                return left + len(listed)
            if listed:
                left += self.discard(mail, listed, found)
        if not self.filed and not self.check:
            read = [uid for uid in waiting(mail, "SEEN UNDELETED") if uid <= state["judged"]]
            if read:
                self.archived += move(mail, read, "Archive")
                left += len(set(read) & set(waiting(mail, "SEEN UNDELETED")))
            self.filed = True
        return left

    def strangers(self, mail, addresses):
        """The addresses the owner has no mail from in Archive and has never written to."""
        always = [str(word).casefold() for word in owner_config.get("mail.always_keep", [])]
        left = {address for address in addresses if ADDRESS.fullmatch(address) and address != USER.casefold()
                and not any(word in address for word in always)}
        for box, field in (("Archive", "FROM"), (SENT, "TO")):
            if left:
                asked("opening " + box, mail.select(box, readonly=True))
                left = {address for address in left if not waiting(mail, '%s "%s"' % (field, address))}
        return left

    def trash(self, mail):
        """Mark everything in Deleted Messages read, and block the senders of its obvious spam."""
        self.opened(mail, TRASH)
        state = self.state
        validity = (mail.response("UIDVALIDITY")[1][-1] or b"").decode()
        if validity != state["trash_validity"]:
            state["trash_validity"], state["trash_judged"] = validity, 0
        new = [uid for uid in waiting(mail, "UNDELETED") if uid > state["trash_judged"]]
        if self.check:
            return len(new)
        # Before the model is asked, so nothing stays unread when it gives no verdict.
        unread = waiting(mail, "UNSEEN UNDELETED")
        for at in range(0, len(unread), BATCH):
            listed = ",".join(map(str, unread[at:at + BATCH]))
            asked("mark read", mail.uid("STORE", listed, "+FLAGS.SILENT", r"(\Seen)"))
        left = len(set(unread) & set(waiting(mail, "UNSEEN UNDELETED"))) if unread else 0
        self.cleared += len(unread) - left
        if not new:
            return left
        new = sorted(new)[:BATCH]
        found = headers(mail, new)
        spam = [uid for uid in found if blocked(found[uid], state)]
        asking = [uid for uid in found if uid not in spam and found[uid]["address"] not in state["allowed"]]
        verdict, forged = judge_spam([found[uid] for uid in asking])
        called = [asking[at] for at in sorted(verdict)]
        fresh = self.strangers(mail, {found[asking[at]]["address"] for at in verdict - forged})
        self.opened(mail, TRASH)
        spam += called
        # A blocked sender that wrote again moves to the end of the list, so the cap drops the silent ones.
        again = {found[uid]["address"] for uid in spam} & set(state["blocked"])
        state["blocked"] = [held for held in state["blocked"] if held not in again] + sorted(again | fresh)
        self.senders += len(fresh)
        # Remembered as deleted, so a message the owner puts back is known for a correction.
        state["deleted"] += [key for key in (found[uid]["key"] for uid in spam) if key not in state["deleted"]]
        state["trash_judged"] = new[-1]
        save(state)
        return left

    def look(self, line):
        # The inbox first, so Junk waiting for a verdict never holds it up.
        inbox, junk = self.inbox(line[1]), self.junk_mailbox(line[0])
        # Last, so it also takes what the two before it have just deleted.
        trash = self.trash(line[0])
        self.left = junk + inbox + trash
        return junk, inbox, trash

    def hold(self, password, until):
        """Look, and look again each time the server reports a change, until the time is up.
        Returns why the last look failed, or None when it was clean."""
        why, line = None, []
        for _ in range(SIGN_INS):
            try:
                line = []
                line.append(signed_in(password))
                line.append(signed_in(password))
                while True:
                    self.look(line)
                    why = None
                    if time.monotonic() >= until:
                        return None
                    until_mail(line, min(QUIET_SECONDS, until - time.monotonic()))
            except FAULTS as error:
                why = " ".join(str(error).split())[:200] or type(error).__name__
                if isinstance(error, Undecided) or "AUTHENTICATIONFAILED" in why or time.monotonic() >= until:
                    break
            finally:
                closed(line)
        return why


def stop(number, frame):
    raise Stopped()


def main(argv):
    password = os.environ.get("ICLOUD_MAIL_PASSWORD")
    state = load()
    run = Pass(state, "--check" in argv)
    if run.check:
        line = [signed_in(password), signed_in(password)]
        print("%d in Junk, %d new junk in the inbox, %d in the trash to look at" % run.look(line))
        closed(line)
        return 0
    signal.signal(signal.SIGTERM, stop)
    try:
        why = run.hold(password, time.monotonic() + PASS_SECONDS)
    except Stopped:
        why = None
    counts = ("%d junk deleted from Junk, %d real moved from Junk to the inbox, %d junk deleted from the inbox, "
              "%d read archived, %d in the trash marked read, %d senders blocked, %d left out of place" % (
                  run.junk, run.rescued, run.promoted, run.archived, run.cleared, run.senders, run.left))
    if not why and run.left:
        why = counts
    now = time.time()
    state["fault"] = (state["fault"] or now) if why else None
    save(state)
    if not why:
        print("ROUTINE-STATUS: ok " + counts)
        return 0
    if now - state["fault"] >= FAULT_SECONDS:
        print("ROUTINE-STATUS: attention no clean sweep for over an hour: " + why)
        return 0
    print("skip: %s; the next pass tries again" % why)
    return SKIP_EXIT


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
