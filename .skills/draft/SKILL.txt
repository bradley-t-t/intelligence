---
name: draft
description: Draft a text or an email for me to send - in a code block I can copy, written the way I actually talk to that person, every claim in it checked against the source before it is written. Use on /draft, or "draft a text", "text him", "write back to them", "reply to this", "draft an email", "put together an email to", "what should I say to". It drafts and stops; nothing is sent, and nothing is placed in a mailbox or a chat.
argument-hint: "[who it is to and what it needs to say, or the thread to answer]"
---

# draft

A message I can copy and send. The reply is the draft and nothing else.

## Text or email

The ask says which: "text", "message", "DM" is a text; "email", "write back",
"reply to this mail" is an email. Where it says neither, a thread in the
mailbox is answered by email, and anything to somebody I usually text is a
text. When it truly could be either, write a text.

## The reply

The draft sits in a fenced code block, so the copy button takes exactly the
thing to send and nothing around it. Plain text inside: no markdown, no bold,
no bullets drawn with symbols, because none of it survives being pasted into
Messages or a mail client.

A **text** is one block: the message, with blank lines between paragraphs if
it has more than one.

````
```text
Hey man, the email stuff you asked for is live. ...
```
````

An **email** is two blocks, because a subject and a body are pasted into two
different fields: the subject on its own, then the body.

````
```text
The subject line
```

```text
First paragraph of the body.

Second paragraph of the body.
```
````

No signature and no sign-off block under an email - the mail client adds mine
and a second one under it reads as a mistake. No name at the end of a text.
No preamble before the block, no notes after it, no offer to change the tone.
Where something could not be confirmed, that is the one thing allowed after
the block: a single plain line naming what it is, so I can settle it before I
send.

Nothing is sent. Nothing is saved as a draft in Outlook, texted, forwarded,
replied to or scheduled. `/draft` produces text and ends, and putting it in
front of anybody is a separate ask that needs my yes for that send. The draft
stays in the reply, and so does every revision after it, however many rounds
it takes. Only an instruction from me naming where it should go moves it out.

After showing a draft, append its last revision to `outcomes.jsonl` beside
this file as `{"date", "name", "handle", "channel", "text", "result"}`: what I
called them, the phone number or email of the thread read below, the draft,
and an empty result. With no handle (a thread only on screen, or a first
message), the result is "not checked: no handle". Create the file under `umask
077` and keep the newest 50 lines (`tail -n 50`). It holds private text, so it
stays on this Mac, never synced or sent.

## Who it is to and where it sits

Read the history before writing a word. The thread on screen, the mail with
them, the session's own record of what was built and why: the question
actually asked is usually two messages back from the last one. Where the
recipient is a client, `~/Development/Deprecated/Records/` and the project tracker hold
what has been agreed with them.

The draft is written as the next message in that history, not as a fresh
announcement. If they asked for the thing, it is the answer to their ask - "the
email stuff you asked for is live", never "I set up something new on the
site". If they are waiting on it, it opens with the thing they are waiting
on. If it is news they did not ask for, it says why it is worth their time in
the first line.

With no argument and no thread, ask who it is to and what it needs to say, in
one line.

## Read back the last one

Before drafting, take the newest line in `outcomes.jsonl` for this handle with
an empty `result`. Find what I sent that handle within 7 days after its date:
texts in `~/Library/Messages/chat.db` opened read-only (`is_from_me=1`,
matched on `handle.id`, `attributedBody` decoded the way
`~/.claude/smyrna-roll-call/rollcall.py` does), mail in Outlook's Sent Items
through AppleScript. Compare the wording with `text` and set `result` to "sent
as is", "edited: <what changed, in a few words>", "not sent" (the source was
read and has no match), or "unknown: could not read sent mail" (New Outlook
blocks AppleScript, or no chat.db here). The same edit seen twice for this
person becomes one line in `lessons.md` naming the kind of edit ("he cuts the
greeting"), never the message text. Never ask me anything for this step.

Then read `lessons.md` and apply every line to the draft about to be written.

## It sounds like me talking to them

The draft is in my voice to that one person, at the distance I keep with them:
a client I joke with gets "Hey man", a new prospect gets a plain greeting and a
full sentence. Take the register from how we already write to each other when
there is any history to read.

- Say the thing, the way it would be said out loud. Contractions, short
  sentences, ordinary words. "It reminds them an hour later", not "a reminder
  is dispatched".
- Lead with what they care about, in their terms: what happens to their
  customers, their inbox, their money. Leave out how it was built, the tools
  behind it and the names of anything they will never see.
- Round where precision is noise to them: "about 40 people", not "41
  recipients". Keep the exact figure where they will act on it: a price, a
  date, an amount owed.
- No lists in a text, and none in an email under five items. No headings. No
  emoji. No stock openers ("Just wanted to let you know", "I hope this finds
  you well"), no inflated claims, no paired sentences built for rhythm.
- Copy names who acts: "you'll get the plan Thursday", never "the plan will
  come through Thursday".
- A text stays short enough to read in one look. If it needs more than two
  short paragraphs, it is probably an email or a call.
- End where the message ends. One easy next step is fine ("let me know if you
  want the discount changed"); a recap of what was just said is not.

## Everything in it is true

A message is a set of claims with my name on them, and the reader will act on
every one. So each claim is checked against the thing it is about before it is
written down, not after:

- **A date, a price, a figure** comes from the record that holds it - Stripe
  read, the database queried, `pricing.js` read, the records directory opened.
  Never from what a figure usually is.
- **What was said before** comes from the thread or the earlier mail, quoted
  back only as it was actually written. Search the mailbox rather than
  reconstruct it.
- **The state of a site, a deploy, a ticket, a fix** comes from the site, the
  deployment, the issue. "It is live" means the page was loaded and the version
  read; "it is fixed" means the fix was found on `main`, not on a branch.
- **A commitment** - a delivery day, a call time, a thing I will do - is only
  written where I have said it or the argument asks for it. The draft never
  promises on my behalf.
- **A name, a role, a company** is spelled as the person spells it, taken from
  their own mail or their site.

A claim that cannot be checked from here does not go in as if it had been. It
comes out, or it goes in as a question to the reader, or it is named in the one
line after the block. A wrong number sent under my name costs more than a
missing one, and a draft that reads well and is wrong is the failure this skill
exists to catch.

This binds hardest on absence and on ease. "We have not heard back", "there
was no invoice for that", "nothing changed on our end" are claims about the
whole mailbox, the whole account, the whole repo, and each is checked the same
way before it is written. The check never appears in the reply; it is what
makes the reply true.
