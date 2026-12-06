# Building and expanding the tree

## Gather the sources first

The answer key comes from material you read, not from memory.

- Pull request: title, description, full diff, comments, and the code around each hunk
  at the PR's head commit. GitHub: `gh pr view`, `gh pr diff`. Other hosts: their CLI or
  API, an MCP connector, or a signed-in browser session. A local clone works for context:
  `git show <sha>:<path>`.
- Ticket: description, acceptance criteria, comments, linked PRs and tickets.
- Topic or problem: authoritative docs, specs or papers. Mark nodes from general
  knowledge `verified: false` until checked.

Record each source on the subject. Pin code sources to a commit:
`repo@<sha>:path:12-30`.

## The root

The root is the subject. Its summary is the one-line gist. Its key points are what an
L2 answer must contain: what changed, why, and who or what it affects.

## First level: 3-7 nodes

Choose nodes that, together, let someone explain the subject well. For a PR or ticket,
draw from these, merging or dropping as the material suggests:

- the problem or motivation: what was wrong or missing before
- each distinct mechanism the change adds or alters, one node each
- configuration and rollout: flags, env vars, defaults, environments, migrations
- the surrounding system the change plugs into
- risks: failure modes, edge cases, what the tests do and do not cover
- alternatives and trade-offs

For a topic: core idea, the mechanism, where it is used, its limits, how it relates to
neighbouring ideas. For a problem: the symptom, the cause, the fix, how to verify it.

## Writing a node

- `id`: stable lowercase slug that names the concept, not the subject:
  `tls-sni-servername`, not `pr175-part3`. General concepts get general ids so other
  subjects can reuse them.
- `title`: a short noun phrase the learner sees.
- `summary`: one or two sentences, true and sourced.
- `key_points`: two to five checkable facts that a good answer must contain, each with
  a file:line or doc reference where one exists. These are the answer key.
- `sources`, `verified: true` once you checked the facts against the sources.
- `atomic: true` only when nothing meaningful sits below the node.

Before adding a node, run `$UT find <words>`. If a matching node exists, link it with an
extra parent. Its level carries over, since understanding is per concept, not per
subject.

## Expanding a node

When `next` says `expand`, read deeper sources for that node and add 2-6 children. Good
children for a node are, in order of usefulness:

1. Its parts: the pieces of code, config or reasoning it is made of.
2. Its mechanism: how it actually works one level down (the library call, the protocol
   step, the data structure).
3. Its foundations: the general concept it relies on (TLS SNI, consistent hashing,
   Lambda memory and CPU). These become reusable general nodes.
4. Its failure modes and edge cases.
5. Its alternatives and history: what else could have been done and why not.

The tree has no floor. A foundation node expands into its own parts and foundations, so
learning can continue as long as the learner wants.
