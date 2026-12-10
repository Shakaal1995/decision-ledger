# decision-ledger

[![CI](https://github.com/Shakaal1995/decision-ledger/actions/workflows/ci.yml/badge.svg)](https://github.com/Shakaal1995/decision-ledger/actions/workflows/ci.yml)

Coding agents can see *what* your code does. They can't see *why* it's that way: why the frontend has its own HTTP wrapper, why nightly jobs take a Postgres lock, why you tried Redis and backed out. So they "simplify" the wrapper away, or add `redis.lock()` back, and the reviewer has to remember the incident from six months ago.

decision-ledger keeps those decisions as small Markdown files next to the code, ties each one to file paths, and serves them to the agent over MCP. Before an agent edits `jobs/nightly.py`, it can ask which decisions apply. After it edits, `check_change` (or a pre-commit hook) flags added lines that break one:

```text
$ ledger check --staged
VIOLATION  web/src/pages/cart.tsx: decision 1 (All HTTP calls go through web/src/api/client.ts) forbids `from 'axios'`
           + import axios from 'axios'
VIOLATION  web/src/pages/cart.tsx: decision 1 (All HTTP calls go through web/src/api/client.ts) forbids `re:\bfetch\(\s*['"]https?://`
           + const r = await fetch("https://api.shop.test/cart")

1 decision(s) apply to this change:
     1  All HTTP calls go through web/src/api/client.ts
```

It's a pure-Python MCP server written from scratch: stdio JSON-RPC, no SDK, no dependencies.

## A decision

`docs/decisions/0002-advisory-locks-for-jobs.md`:

```markdown
---
id: 2
title: "Scheduled jobs take a Postgres advisory lock"
status: accepted
date: 2026-05-19
paths: ["jobs/**"]
forbid: ["redis.lock(", "re:time\\.sleep\\(\\s*\\d{2,}"]
tags: [jobs, postgres, concurrency]
---
## Context
Two app servers both ran the nightly billing job after a deploy overlapped, and customers were charged twice.

## Decision
Every scheduled job runs inside `with advisory_lock(conn, JOB_ID):` and exits quietly if the lock is taken.

## Consequences
Jobs need a stable numeric id. Long sleeps inside a job hold the lock, so don't add them.
```

- `paths`: globs, where `**` matches any depth (including none). The decision applies to files that match.
- `forbid`: literal strings, or `re:` regexes, that must not appear in **added** lines of a change to those paths. Optional. Most decisions are guidance, not rules.
- `status`: `proposed`, `accepted`, `superseded`, `deprecated` or `rejected`. Only `accepted` decisions are enforced. A newer accepted decision with `supersedes: [2]` automatically marks 2 as superseded.

The format is close to the usual ADR/MADR files, so existing ADRs only need the frontmatter added. [examples/](examples) has three decisions, one of them rejected.

## Install

```bash
pipx install git+https://github.com/Shakaal1995/decision-ledger
cd your-repo
ledger install claude      # writes .mcp.json; also: cursor, gemini, vscode
ledger new "All HTTP calls go through the client wrapper" --paths 'web/src/**/*.ts' --forbid "from 'axios'" --status accepted
```

As a pre-commit hook (`.git/hooks/pre-commit`, or with the pre-commit framework as a `system` hook):

```bash
#!/bin/sh
exec ledger check --staged -q
```

## MCP tools

| tool | what the agent gets |
|---|---|
| `decisions_for_path` | accepted decisions that apply to a file, with the Decision section |
| `search_decisions` | BM25 search over titles, tags and text. Accepted decisions rank above inactive ones. |
| `get_decision` | the full Markdown of one decision |
| `check_change` | changed paths and/or a unified diff in, then the relevant decisions and any `forbid` violations out |
| `record_decision` | writes a new decision file. It's always saved as `proposed`: an agent can suggest a decision, and a person accepts it. Start the server with `--allow-accept` to change that. |

The server also lists each decision as a resource (`decision://2`), and its `instructions` tell the agent to check decisions before editing and to raise conflicts with you instead of working around them. Decision files are re-read on every call, so edits show up immediately.

## CLI

```
ledger list [--all]            ledger for <path>            ledger search <words>
ledger check [--staged | --diff FILE | PATHS]   (exit 1 on violation)
ledger new "title" [--paths ...] [--forbid ...] [--context ...] [--decision ...] [--status accepted]
ledger lint                    duplicate ids, unknown statuses, missing Decision section, broken supersedes,
                               invalid forbid regexes, forbid without paths, accepted paths that match no file
ledger serve [--allow-accept]  ledger install claude|cursor|gemini|vscode
```

`ledger lint` is worth running in CI. A decision whose `paths` no longer match any file usually means the code moved, and the decision silently stopped applying.

## Notes

- `forbid` only looks at added lines, so deleting a forbidden call is never flagged, and existing code doesn't block unrelated commits.
- A single `*` in `paths` follows `fnmatch` rules and also matches across `/`. Use `**` when you mean "any depth", and be specific when you mean "this directory only".
- This is guidance with a tripwire, not a policy engine. An agent determined to violate a decision can write the same thing in a way your `forbid` patterns don't cover. Pair it with code review.

## Tests

21 tests: frontmatter parsing (escapes, lists, comments), glob semantics, supersession, BM25 ranking, diff parsing and violations, decision writing, lint, every MCP method in-process and the real server over stdio (including a parse error and a batch request), the pre-commit flow against a real git repo, and `install` for all four agents.

MIT licensed.

If it keeps your agent from undoing a decision, a star or a follow is appreciated.
