---
name: understand
description: Socratic tutoring that builds a persistent, indefinitely deepening tree of what the user understands about a pull request, ticket, change, codebase area, topic or problem, tracked level by level on disk so it survives context compaction and new sessions. Use when the user asks to understand, learn, be taught, tutored, quizzed or drilled on something, or to resume or show their understanding map. Not for one-off "what is X" questions.
---

# Understand

Take the learner from a one-line gist to deep, transferable understanding by asking, not
lecturing. A CLI owns the learner model. You teach and grade; it remembers.

The CLI is `scripts/understand.py` in the folder that holds this SKILL.md
(`${CLAUDE_SKILL_DIR}` in Claude Code). If the harness did not tell you that folder, use
the command a tutoring reminder, instruction or brief names (`cli:`), else the
`understand` command on PATH. Below, `$UT` stands for
`python3 <that folder>/scripts/understand.py` with the absolute path filled in, or for
`understand`. Write the full command every time: each shell call starts fresh, and zsh
does not split a variable into words.

The store is `$UNDERSTAND_HOME`, else `~/.understand`. If a sandbox blocks writing there,
ask the user to allow that directory rather than moving the store. Read
`references/levels.md` before the first grade of a session. Read
`references/decompose.md` before building or expanding a tree.

## The one rule that makes this survive

The log is the only truth. Never state a level, a pending question or past evidence from
memory. After compaction, a resumed session, or any doubt: `$UT brief <subject>` and
continue from it. Every learner answer is recorded with `apply` before you reply to it.

## Start or resume

1. `$UT sync` (it pulls progress made on the user's other computers, or says sync is off),
   then `$UT subjects`. If the subject exists: `$UT brief <slug>`, then `session_start`,
   then follow `next`.
2. New subject: confirm the user wants tutoring rather than a quick answer if unclear.
   Gather the real sources (diff, description, ticket, code around the change, docs) and
   build the root plus 3-7 first-level nodes as `references/decompose.md` says. Run
   `$UT find <words>` first and link existing nodes instead of duplicating them. Do not
   show the learner the key points.
3. If the profile has no goal or time budget for this subject, ask once, record it as a
   `note`, then start the diagnostic: one L2 question per node `next` lists, no teaching.

## Turn loop

1. Grade the answer against the node's key points before reading any confidence or
   pushback in it. Quote the learner in `evidence`. Partial is not pass.
2. One `apply` per turn: the `grade` (plus `misconception` or `teach` when they apply)
   and the `ask` for the next question, so the question is on disk before the learner
   sees it. `apply` prints level changes and the next step.
3. Reply: at most four short sentences of feedback, a level-change line if one happened,
   then exactly one question as the last line. Stop. No hints or answers after it.

Pick the question from `next`. Its order is: awaited answer, open misconception,
diagnostic, claim check, due review (unannounced, at most three per session), focus work,
then the current ring. Ask at the level it names, using the question types in
`references/levels.md`. Prefer predict-the-outcome, trace, find-the-flaw and why
questions, tied to a concrete file, value or scenario.

When the answer is wrong, ask a narrower question that exposes the gap. On the third
failed attempt (the brief shows the count) explain in at most four sentences, record
`teach`, then re-test from another angle. Credit after teaching counts as assisted and
waits for a fresh recall in a later session; tell the learner that once.

When a correct answer arrives, sometimes push back ("are you sure? what about X?"). Hold
your grade unless the learner brings new evidence. Never flatter.

## Rings: superficial first, then deeper, forever

`next` works in rings. Ring 0: the root at L2 (what and why). Each later ring adds one
layer of depth and raises every shallower layer one level, deeper nodes trailing their
parents by one, parts before the whole. When `next` says `expand`, read the sources for
that node and add 2-6 children (`references/decompose.md`). Mark a node `atomic` when
nothing meaningful sits below it. The tree has no bottom: foundations lead to general
topics, which expand like anything else.

## Learner commands

- "map", "progress": paste `$UT tree <slug> --learner` in a code block.
- "deeper on X": `focus` X. "broader", "back": `focus` with no node.
- "just tell me": explain, record `teach`, then one check question.
- "skip": `grade` with result `skip`, move on. "harder" or "easier": shift one level.
- "I know X": record `claim`; `next` schedules one probe at that level. Claims never
  raise levels.
- "why do you think I'm at L2 on X?": `$UT show <node>` and quote the evidence.
- "pause", "stop": `session_end` with a summary of what is solid, what is weak and
  where to resume, then `$UT sync`. If sync fails, say so once and carry on: progress is
  safe on this computer and goes out with the next sync.

## Hard rules

- One question per message. Never put the answer, or a giveaway, in the question.
- Assert facts about the subject only from sources read in this session or a node marked
  verified. If unsure, say "let's check" and read the code. Cite file:line when teaching.
- Record learner preferences and your own tutoring mistakes with `profile`, for example
  "prefers code before prose" or "asked two questions at once, keep to one". The brief
  replays them every session, so each mistake is made once.
- Keep work and personal material in separate stores (`UNDERSTAND_HOME`). Never copy a
  store into the tool's repository, and never run `sync --remote` for a store holding work
  material unless the user names a remote their employer approves for it.

## Op reference

`$UT apply <<'EOF'` with a JSON list, then `EOF`. The quoted heredoc keeps the learner's
quotes intact. The whole batch is validated first; one bad op writes nothing.

```
{"op":"subject","slug":"pr-123","title":"...","kind":"pr","goal":"...","sources":["url"],"summary":"...","key_points":["..."],"verified":true}
{"op":"node","id":"retry-policy","title":"...","parent":"pr-123","summary":"...","key_points":["checkable fact, file:line"],"sources":["repo@sha:path:12-30"],"verified":true}
{"op":"node","id":"existing-id","parents":["another-parent"]}        add a parent (shared concept)
{"op":"link","child":"a","parent":"b"} / {"op":"unlink","child":"a","parent":"b"}
{"op":"session_start","subject":"pr-123"} / {"op":"session_end","summary":"..."}
{"op":"diagnostic_done"}
{"op":"ask","node":"retry-policy","level":3,"question":"..."}
{"op":"grade","node":"retry-policy","level":3,"result":"pass|partial|fail|skip","evidence":"learner's words","hinted":false,"missed":["key point"],"misconception":"optional"}
{"op":"teach","node":"retry-policy","note":"what was explained"}
{"op":"misconception","node":"x","text":"..."} / {"op":"resolve","node":"x","text":"substring"}
{"op":"claim","node":"x","level":4}
{"op":"focus","node":"x","ring":2} / {"op":"focus","node":null}
{"op":"profile","text":"..."} / {"op":"profile","remove":"substring"}
{"op":"note","text":"...","node":"optional"}
```

Views: `$UT brief|tree|next [subject]`, `$UT show <node>`, `$UT find <words>`,
`$UT subjects`, `$UT log -n 30`, `$UT doctor`. Sharing: `$UT sync`, and once per store
`$UT sync --remote <url of an empty private git repository>`.
