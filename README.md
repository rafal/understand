# understand

A Socratic tutor for coding agents: Claude Code, Codex, OpenCode, Antigravity, DeepSeek
Harness, or any agent that reads Agent Skills folders. Give it a pull request, a ticket, a topic or a
problem; it questions you from the one-line gist down to edge cases and foundations, and
tracks what you understand as a tree that can keep growing for as long as you want to
learn.

The agent teaches and grades. A small Python CLI (standard library only) owns the learner
model, so compaction, a crash or a new session loses nothing.

## How it tracks understanding

Every concept is a node with a level:

| Level | Name | You can |
| --- | --- | --- |
| 1 | gist | say what it is in one line |
| 2 | explain | explain what and why |
| 3 | trace | predict concrete behaviour, step through the code |
| 4 | analyze | handle edge cases, failure modes, trade-offs |
| 5 | transfer | critique it, apply it elsewhere, teach it |

Levels come only from graded answers, with the learner's words kept as evidence. Claims
("I know this") schedule a check but never raise a level. Answers given right after the
tutor explained something count as assisted and wait for a fresh recall in a later
session.

Progress moves in rings. Ring 0 asks for the gist of the whole subject. Each later ring
adds one layer of depth and raises every shallower layer one level:

```
ring 0   root L2
ring 1   root L3   depth 1 L2
ring 2   root L4   depth 1 L3   depth 2 L2
ring 3   root L5   depth 1 L4   depth 2 L3   depth 3 L2
```

Within a ring it finishes one branch, parts before the whole, then moves to the next.
When a ring needs a layer that does not exist yet, the tutor expands the node from its
sources. Foundations ("TLS SNI", "Lambda memory and CPU") become general nodes shared by
every subject that touches them, so the tree has no floor. Spaced reviews, misconception
repair and a diagnostic at the start are scheduled by the CLI, not left to the model.

## Why it survives LLM failure modes

- State is an append-only JSONL event log, folded on every command. No cache to go
  stale. A torn line from a crash is skipped; writes are locked and fsynced.
- Every answer is recorded, together with the next question, before the tutor replies.
  `brief` rebuilds the whole picture: tree, awaited question, misconceptions, pacing,
  profile and the answer key for the next node.
- Hooks re-inject the state where a harness allows it (table below). The hook finds its
  tutoring session by agent session id, then by a marker the CLI prints into the
  transcript, then by the directory the session was started from.
- Every brief and reminder names the exact CLI command and store, so an agent that lost
  the skill text in a summary can still rebuild its state.
- Without hooks the protocol still holds: the skill, and an always-on instruction where a
  harness re-reads one after compaction, tell the agent to rebuild from `brief` first.
- Key points carry sources, and nodes are flagged until verified against them.
- Tutoring mistakes and your preferences go into a profile that every brief replays, so
  each failure improves the next session.

`skills/understand/references/pedagogy.md` lists what was copied from Khanmigo, ALEKS,
Math Academy, FSRS, ChatGPT Study Mode, LearnLM and the Jane Street socratic-tutor skill,
and what was set aside.

## Install

Python 3.8 or newer. The skill is a standard Agent Skills folder, so the same files serve
every harness; only the wiring that brings the state back after compaction differs.

| Harness | Install | How state comes back after compaction |
| --- | --- | --- |
| Claude Code | plugin, below | SessionStart hook injects the brief after compaction and on resume; UserPromptSubmit adds a one-line reminder to every prompt |
| Codex | plugin, below | the same hooks, once trusted in `/hooks` |
| OpenCode 2.x (1.x too) | `./install.sh opencode` | plugin puts the brief into the compaction request and a reminder into every model request |
| Antigravity | `./install.sh antigravity` | plugin with a PreInvocation hook (reminder once per user message) and an always-on rule; Antigravity has no compaction event |
| DeepSeek Harness | `./install.sh dsh` | always-on instruction in `~/.dsh/AGENTS.md`, which DeepSeek Harness adds back after every compaction |

Claude Code and Codex, from GitHub `<user>/understand` or a local path:

```sh
claude plugin marketplace add <user>/understand
claude plugin install understand@understand-tutor
codex plugin marketplace add <user>/understand
codex plugin add understand@understand-tutor
```

`./install.sh <target>...` does the rest:

- `opencode`: links the skill into `~/.config/opencode/skills` (or `$XDG_CONFIG_HOME`) and
  the plugin into `plugins/`, picking `opencode/understand.js` for OpenCode 2 or
  `understand-v1.js` when `opencode --version` reports 1.x.
- `antigravity`: creates the plugin folder `~/.gemini/config/plugins/understand` with the
  skill, the hook and the rule. Delete that folder to uninstall.
- `dsh`: links the skill into `~/.dsh/skills` (or `$DSH_HOME`) and adds a marked block to
  `AGENTS.md` there, keeping a `.bak` copy. Running it again replaces the block.
- `claude`, `agents` (`~/.agents/skills`, read by Codex, OpenCode and DeepSeek Harness):
  plain skill links, for when you do not use a plugin.
- `bin`: an `understand` command in `~/.local/bin` for your own shell.

Use one route per agent (plugin or link, `~/.agents/skills` or the harness folder), or the
skill shows up twice.

Sandboxes: the store lives outside the workspace, so allow writes to it once.
- Codex: `[sandbox_workspace_write] writable_roots = ["/home/you/.understand"]` in
  `~/.codex/config.toml`.
- DeepSeek Harness runs its shell in a workspace-write sandbox. Headless takes
  `--add-dir ~/.understand`. Other profiles take `additionalWritableRoots` on the
  `sandbox-policy` entry in `$DSH_HOME/profiles/<profile>/cordis.patch.yml`; a patch
  replaces that entry's whole config, so copy `mode` and `workspaceRoot` from
  `dsh <profile> --dump-default-config`.
- Antigravity asks before each shell command by default, the tutor's CLI calls included.
  Allow them when it asks.

For any other harness, put `instructions/always-on.md` (with the CLI path filled in) in
its global instructions file.

On Windows, if `python3` is not on PATH, change it to `py -3` in `hooks/hooks.json`,
`antigravity/hooks.json`, `opencode/*.js` and `instructions/always-on.md`.

### Tested

No real model or account was used. The live checks run the installed harness against a
scripted model on 127.0.0.1: an OpenAI-compatible one in `tests/fake_model.py`, and for
Antigravity a fake of its Google endpoints in `tests/antigravity_live.py`.

- Claude Code: the plugin validates. Both hooks ran on a real session transcript.
- Codex 0.171, `tests/codex_live.py`: `codex exec` with the plugin installed from this
  folder. Its hooks run (trust was bypassed for the run), the skill is offered, `brief`
  runs in the Codex shell, the thread's next prompt gets the reminder, and a new thread
  in the same folder gets nothing. Codex passes the thread id to shell commands as
  `CODEX_THREAD_ID`, which the tutor records to recognise the thread.
- Sync, `NetworkSync` in the unit tests: two computers with separate homes, git config
  and generated names share progress through a git server over TCP, both ways, including
  a spell offline. Once by hand through a private GitHub repo over HTTPS with the GitHub
  CLI as credential helper: a fresh clone of the engine with no git identity and this
  computer's store each received the other's change. SSH logins were not tried.
- OpenCode 2.4.3, `tests/opencode_live.py`: a real `opencode serve` session. The skill is
  discovered and offered, loading it gives the model its folder, the plugin loads, the
  reminder appears once the CLI's marker is in a tool result, and the brief reaches the
  compaction request. The 1.x plugin is checked only through Node.
- DeepSeek Harness (desktop app CLI, headless profile), `tests/dsh_live.py`: real runs
  with network blocked except localhost and telemetry off. The skill is offered, loading
  it gives the model its folder, `brief` runs in the harness shell, and after a real
  automatic compaction the instruction is added back after the summary. Its shell sandbox
  was off for the run, so the `--add-dir` advice is untested.
- Antigravity (language server 1.11.0 from the desktop app), `tests/antigravity_live.py`:
  the real server runs headless with network blocked except localhost. The plugin, skill,
  rule and hook all load enabled, the skill and the always-on rule reach the model, `brief`
  runs in its shell after the permission prompt is allowed, and the PreInvocation hook's
  reminder reaches the model after the marker appears and again on the next user message.
  The fake turns on the server-side feature flags that gate customizations, so a flag
  change on Google's side is not covered. Antigravity has no compaction event and its own
  compaction was not triggered. The rule is sent with every model request, so it does not
  depend on one.

## Stores and privacy

The repository holds only the engine. Learner data lives in the store:
`$UNDERSTAND_HOME`, else `~/.understand`. Keep separate stores for separate worlds, for
example `UNDERSTAND_HOME=~/.understand-work` on a work machine. Never copy a work store
into this repository or a personal remote.

Every harness on one computer reads and writes the same store, so a session started in
Claude Code can be continued in Codex, OpenCode, Antigravity or DeepSeek Harness: ask the
new agent to resume and it runs `brief`.

Each computer appends only to its own file, `logs/<computer>.jsonl`, and the CLI merges
them in order. Each event records how many events its writer had seen and is never
stamped earlier than the newest one, so a computer with a wrong clock cannot put an answer
before its question. Things that belong to one computer stay in
`~/.config/understand` (`%APPDATA%\understand` on Windows): its name, its open
sessions and hook state.

## Continue on another computer

Get the engine on the new computer with `git clone` (or the plugin commands above) and
install it for your harnesses as on the first one. Then move the progress in one of two
free ways, one per store:

- **A private git repository** (for example on GitHub). Create it empty, then run this on
  the first computer and again on each other one:

  ```sh
  python3 /path/to/understand.py sync --remote https://github.com/<you>/understand-progress.git
  ```

  The first computer pushes its store. A computer without a store clones it, and one that
  already has a store merges the two once. From then on the tutor runs `sync` when a
  session starts and after it ends. Sync only adds this computer's file and takes the
  others' files, so it never conflicts. If it fails (offline, no credentials), progress
  stays on the computer and goes out with the next sync. Git uses your normal
  credentials and is told never to prompt, so set up SSH keys or a credential helper
  first. With the GitHub CLI, `gh auth login` and then `gh auth setup-git` is enough for
  HTTPS URLs.
- **A folder your computers already sync** (Google Drive, iCloud Drive, OneDrive,
  Dropbox): set `UNDERSTAND_HOME` to the same folder on each computer. Each computer
  writes only its own file, so the sync service never sees two writers. Do not put a
  git-synced store in such a folder.

No paid account or cloud project is needed. The CLI uses only Python and git, and any
harness you already pay for, or a free tier, can run the tutor.

## Effect on normal work

Hooks fire on every prompt (in Antigravity, before every model call), whether or not you
are learning. Outside a tutoring session `hook.py` reads one small file and exits: about
30 ms, Python's start-up, and nothing is added to the conversation. While a session is
open on the computer (it closes on "stop", or after 6 hours idle), other conversations
pay about 90 ms per prompt and still get nothing, because the reminder only goes to the
conversation that ran the tutor: it is recognised by its agent session id (Claude Code,
Codex) or by the tutor's marker in its transcript, and a conversation with neither gets
nothing. The OpenCode plugin runs inside OpenCode and calls the
CLI only in a conversation where the tutor ran. What every conversation does
carry: the skill's one-line description in each harness, and in Antigravity and DeepSeek
Harness the four-line always-on instruction. To remove even that, uninstall the harness's
links.

## CLI

```sh
ut() { python3 /path/to/understand/skills/understand/scripts/understand.py "$@"; }
ut subjects                  # what you are learning
ut tree [subject] --learner  # your map
ut brief [subject]           # everything the tutor needs to resume
ut next [subject]            # what to ask next and why
ut show <node>               # answer key, evidence and history for one node
ut find <words>              # reuse existing concepts
ut log -n 30                 # recent events
ut sync [--remote <url>]     # share progress with your other computers
ut doctor                    # log health, orphans, unverified nodes
```

Writes go through `apply` with JSON ops; see `skills/understand/SKILL.md`.

## Develop

```sh
python3 -m unittest discover -s tests -v
OPENCODE_BIN=/path/to/opencode python3 tests/opencode_live.py
DSH_BIN=/path/to/dsh python3 tests/dsh_live.py   # macOS, uses sandbox-exec
CODEX_BIN=/path/to/codex python3 tests/codex_live.py   # macOS, uses sandbox-exec
AGY_LS_BIN=/Applications/Antigravity.app/Contents/Resources/bin/language_server \
  python3 tests/antigravity_live.py               # macOS, uses sandbox-exec
claude plugin validate .
```

The live checks also run inside the unit tests when `OPENCODE_BIN`, `DSH_BIN`,
`AGY_LS_BIN` or `CODEX_BIN` is set.
