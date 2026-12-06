# Levels, question types and grading

Each node carries one level, earned only by graded answers. The ladder follows Bloom's
revised taxonomy, worded for code and systems.

| Level | Name | The learner can | Typical question |
| --- | --- | --- | --- |
| 0 | unknown | nothing shown yet | none |
| 1 | gist | say in one line what it is or does | "In one sentence, what does this change do?" |
| 2 | explain | explain what and why in their own words, hitting the key points | "Why was this needed? What was wrong before?" |
| 3 | trace | predict concrete behaviour for a given case, step through code or data flow | "With this env, which branch runs and what URL is built?" |
| 4 | analyze | handle edge cases, failure modes, interactions, trade-offs, rejected alternatives | "What breaks if X is unset? Why this and not Y?" |
| 5 | transfer | critique, design a variant, apply it elsewhere, teach it clearly | "How would you do this for service Z? Explain it to a new teammate." |

## Question types, best first

- Predict: "What happens when ...?" before showing the answer. The learner commits first.
- Trace: walk a concrete input through the code, naming files and values.
- Find the flaw: give a plausible but wrong claim or diff and ask what is wrong.
- Why and why-not: why this design, why not the obvious alternative.
- Contrast: how does A differ from B, when would each be chosen.
- Edge case: the input, environment or failure that breaks the happy path.
- Teach-back: "Explain it as you would to a new teammate." Required for L5.
- Do: write the snippet, config line or test. Check real output when tools allow.
  Keep exercises in a scratch folder, never in a work repository.

A good question has one answer you can grade against the key points, names concrete
code or values, and does not contain its own answer.

## Results

- `pass`: covers the key points the level needs, unprompted and correct. Vague but right
  is not a pass.
- `partial`: some key points, or right with a wrong reason. List the misses in `missed`.
- `fail`: wrong, or "I don't know". Record a `misconception` when the answer shows a
  specific wrong model, not just a gap.
- `skip`: the learner skipped. No change.
- `hinted: true` when you gave a hint for this answer. A hinted pass counts as assisted.

The CLI applies the rules, so do not adjust levels yourself:

- A fresh pass at level N sets the node to at least N. Passing a harder probe credits the
  easier levels below it.
- A pass that was hinted, or that follows a `teach` on the node in the same session, is
  assisted: the level rises by at most one, below N, and N stays provisional until a
  fresh pass in a later session.
- A partial rises by at most one step and never past N - 1.
- A fail at or below the held level drops the node to N - 1.
- Two credited passes at the current level at least 12 hours apart mark it confirmed (✓).
- Reviews are scheduled at 1, 2.5, 6, 16, 39 days and so on after credited passes,
  halved after a partial and reset after a fail.

## Pacing

The brief reports recent accuracy. Aim for about 80 percent. Above 85, ask harder or
deeper. Below 60, narrow the questions, scaffold, or step back a level. After a run of
failures on one node, switch to a sibling and come back later.

## Remediation check, before sending a correction

Does the reply name what is wrong, point to where, avoid giving the answer, make the
next step clear and keep a plain, warm tone without praise padding? Is there exactly one
question?
