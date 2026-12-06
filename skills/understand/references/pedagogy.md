# Where the design comes from

What other tutors and learning systems do, what this skill copies, and what it set aside.
The tutor does not need this file to run a session.

## Copied

| Pattern | Source | Here |
| --- | --- | --- |
| One question at a time, wait, strict levels 0-5, devil's advocate, no flattery | Jane Street `socratic-tutor` skill | Turn loop, hard rules |
| Code owns the learner model; give the model a plain-text summary of recent attempts and unmet prerequisites (raw JSON did not help) | Khan Academy, https://blog.khanacademy.org/?p=21314 | CLI is the only truth; `brief` is plain text |
| Give the tutor the worked answers to stop it inventing them | Kestin et al. 2024 Harvard physics tutor RCT, press coverage | `key_points` and `sources` per node, `verified` flag |
| Two or three tries, then reveal; revealed answers earn no credit and come back soon | ChatGPT Study Mode prompt (user-extracted copy) | Attempt counter, `teach` makes credit assisted and provisional, review next day |
| Outer fringe: teach what the learner is ready for | Knowledge Space Theory, ALEKS | Rings: a layer opens once the one above it holds |
| Diagnostic placement before teaching; passing a hard item credits easier ones | ALEKS, Math Academy, Jane Street | `diagnose` steps; a pass at N sets the level to at least N |
| Mastery learning and layering: move on when the prerequisite holds, mix reviews in | Math Academy, https://mathacademy.com/how-our-ai-works | Ring order, reviews capped at three per session |
| Spaced retrieval with growing intervals | FSRS, Anki, Duolingo half-life regression | 1, 2.5, 6, 16 ... day intervals, halved or reset on misses |
| Keep success near 80 percent | Math Academy, Duolingo Birdbrain | `brief` pacing line |
| Restate, apply, teach back | ChatGPT Study Mode, Claude learning mode | L3 trace, L5 transfer and teach-back |
| Learn by doing for code | Claude Code learning output style | "Do" question type, in a scratch folder |
| Learner goals and preferences asked once and reused | Khanmigo, Study Mode | `profile` and `note`, replayed in every brief |
| Separate hard rules from style; keep the prompt short | LearnLM, Khan prompt engineering | Mechanics in the CLI, short SKILL.md |
| Check a correction against a remediation rubric | MRBench, https://arxiv.org/html/2412.09416v2 | Checklist in `levels.md` |

## Pitfalls and the countermeasure for each

- Context compaction or a new session loses the state: append-only log, `brief`, and the
  plugin's SessionStart hook that re-injects the brief after compaction and on resume.
- Long sessions drift from the protocol: UserPromptSubmit hook adds a one-line reminder,
  with the awaited question, while a session is active.
- Giving away answers: one question per message, answers revealed only after three
  attempts, revealed answers earn assisted credit only.
- Sycophancy and backing down: grade before reading pushback, record the grade before
  replying, change it only on new evidence; claims never raise levels.
- Illusion of mastery: confirmation needs two credited passes at least 12 hours apart.
- Made-up facts: sourced key points and the `verified` flag.
- Shell quoting mangles the learner's words: ops go through a quoted heredoc as JSON.
- Half-written log after a crash: the torn line is skipped and the next append starts
  on a fresh line; every write is fsynced under a lock.
- The same mistake every session: `profile` records tutoring lessons that the brief
  replays, so a failure improves later sessions.

## Considered and set aside

- Bayesian Knowledge Tracing and FSRS stability numbers: they need fitted parameters and
  many answers per skill. A learner here gives a handful of answers per node, and an LLM
  grader is not calibrated enough to feed them. Discrete, auditable rules fit better.
- Math Academy's implicit repetition (credit flowing to prerequisites): in this tree a
  parent is the whole and its children are its parts or foundations, so passing the
  parent says little about a foundation one level down. Shared nodes carry credit across
  subjects instead.
- A separate grader subagent: Khan cut answer giveaways with one, but it doubles the cost
  of every turn. Worth adding for a final assessment if grading proves lenient.
- Elo or IRT question difficulty: needs a question bank. Questions here are generated per
  node.
