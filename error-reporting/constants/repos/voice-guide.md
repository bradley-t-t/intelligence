# Trenton's voice for the profile READMEs

Source: everything he typed himself. That's 289 entries in `claude-code-user-messages.txt` plus `claude-user-messages.md`; `claude-user-messages-more.md` was empty. About half the Claude Code entries were skipped because they weren't him typing: Sunday voice-judge payloads (HIS QUESTION / SPEECH blocks, where only the quoted question is his), "reply with exactly ..." test prompts, relayed notes, and pasted tables. Nothing from his GitHub, which he didn't write.

## How he actually writes

- **Short.** Most messages are under 15 words. Long ones are a list of separate short points, not paragraphs. "1 sentence per idea." "Be concise I am not reading a book."
- **Plain words.** "English" is a full message: it means say it in normal words. He does use technical terms when he knows them (SSH, DNS, repo, subdomains, hook, local model), but he never dresses them up.
- **Says what it is, then stops.** "TCP checks every packet arrives in order, UDP just sends them" is the register. A simple yes would've sufficed.
- **Decisions are requirements, stated flat.** "It should just deny in words and in action unless I explicitly approve the change." "Not now, keep saves local." "We need the emails to come from the domain." "There is no partly about it." No hedging, no "aims to".
- **Cares about the actual result.** He calls out things that sound good but miss the point: "Sounds like good practice vs what I asked for." "I didn't ask for a changelog." He wants "an elegant solution" and work that looks like "the most advanced engineers in the world" built it.
- **Show, don't announce.** "You need to structure things to show that I am a one man show, not literally tell people at every corner." "12 client sites, all live is dumb copy. Just say something like here's my work."
- **Hates in writing:** corny or AI-sounding copy, filler, things that didn't need saying, counts and stats nobody asked for, process narration, telling the reader about the author, over-explaining. "Try again don't be corny." "Human like, please."
- **Casing and punctuation:** normal sentence case, few commas, contractions everywhere, the occasional fragment. Questions are blunt ("What is the game written in?").
- **Tone:** dry, direct, confident about scope ("this is like a 1 day project at most"). The profanity and insults are aimed at the assistant, not part of how he describes his work. Leave them out.

## Profile README rules

1. Keep the senior technical depth: architecture, how the pieces fit, the tradeoffs. Say each idea in plain words, one or two short sentences.
2. One idea per sentence. Lists over paragraphs. If a sentence doesn't add a fact, cut it.
3. State design choices as decisions, with the reason in a few words. "X does Y. Z would break when ..." Not "we chose to leverage".
4. Lead with what it does. No backstory, no who-it's-for pitch, no telling the reader how good it is.
5. No counts or stats unless they're a real spec (a timeout, a cap, a port). No "N sites", "N users" bragging.
6. No hedging (aims to, designed to help, helps you), no hype, no exclamation points, no em dashes, no "seamless", "robust", "leverages", "powerful".
7. Contractions and fragments are fine. Sentence case. First person ("I run it on the Pi") only where he'd naturally say it.
8. No profanity or insults.
9. Code-backed, always. If a section doesn't earn its place, delete it.

## Target lines (paraphrased examples)

- A Claude Code hook. Ask a question and Claude answers it instead of editing your code.
- Reading and searching still work. Edits, commits and deploys don't.
- A command it doesn't recognize counts as a change. A wrong guess that way costs a retry, not your code.
- Every frame goes through one queue and one processor thread. Order is never in question.
- The sim runs on a seeded generator, so a replay gives the same frames every time.
- Only the secret is encrypted. Names and tags stay plain so search never needs the key.
- The tool isn't registered without the flag. Nothing to argue with.
- Expiry is checked on read. No cleanup job to forget.
- Saves stay local unless you sign in.
- The world script does one search for the whole map. Each door just reads the result.
- If the judge is down, the reply goes through and you see a note saying so.
- One defect, one ticket, across every deploy.
- The model never builds its own prompt. The server does.
