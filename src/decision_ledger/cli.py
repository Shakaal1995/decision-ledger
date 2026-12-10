"""ledger: architecture decisions your coding agent actually reads.

    ledger new "Use Postgres advisory locks for cron jobs" --paths 'jobs/**' --forbid 'redis.lock('
    ledger list [--all]
    ledger for src/api/client.ts
    ledger search "http client"
    ledger check [--staged | --diff FILE | PATH ...]     # exit 1 on a violation (pre-commit friendly)
    ledger lint
    ledger serve                                          # MCP server on stdio
    ledger install claude|cursor|gemini|vscode            # register the MCP server for this repo
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from . import __version__
from .ledger import DEFAULT_DIR, Ledger, parse_unified_diff
from .mcp import serve


def _root(a) -> Path:
    if a.root:
        return Path(a.root)
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10)
        if top.returncode == 0:
            return Path(top.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return Path.cwd()


def _c(code: str, s: str) -> str:
    return f"\033[{code}m{s}\033[0m" if sys.stdout.isatty() and not os.environ.get("NO_COLOR") else s


def cmd_new(a) -> int:
    lg = Ledger(_root(a), a.dir)
    d = lg.record(a.title, a.context or "_Why was this needed?_", a.decision or "_What did we decide?_", a.consequences or "",
                  a.paths, a.forbid, a.tags, a.status, a.supersedes)
    print(f"wrote {d.path.relative_to(lg.root)}")
    return 0


def cmd_list(a) -> int:
    lg = Ledger(_root(a), a.dir)
    for d in lg.decisions:
        if not a.all and d.status in ("superseded", "rejected", "deprecated"):
            continue
        col = {"accepted": "32", "proposed": "33"}.get(d.status, "90")
        print(f"{d.id:>4}  {_c(col, f'{d.status:<10}')}  {d.title}" + (f"  [{', '.join(d.paths)}]" if d.paths else ""))
    if not lg.decisions:
        print(f"no decisions in {lg.dir.relative_to(lg.root)}/ yet: `ledger new \"title\"`")
    return 0


def cmd_for(a) -> int:
    lg = Ledger(_root(a), a.dir)
    ds = lg.for_path(a.path, a.all)
    for d in ds:
        print(f"{d.id:>4}  {d.title}  ({d.status})\n      {d.section('Decision').splitlines()[0] if d.section('Decision') else ''}")
    if not ds:
        print("no decisions apply")
    return 0


def cmd_search(a) -> int:
    for d, s in Ledger(_root(a), a.dir).search(" ".join(a.query), a.n):
        print(f"{d.id:>4}  {s:>5.2f}  {d.title}  ({d.status})")
    return 0


def cmd_check(a) -> int:
    root = _root(a)
    lg = Ledger(root, a.dir)
    if a.diff:
        changed = parse_unified_diff(Path(a.diff).read_text() if a.diff != "-" else sys.stdin.read())
    elif a.paths:
        changed = {p: [] for p in a.paths}
    else:
        args = ["git", "diff", "--unified=0"] + (["--cached"] if a.staged else ["HEAD"])
        p = subprocess.run(args, cwd=root, capture_output=True, text=True)
        if p.returncode != 0:
            print(p.stderr.strip() or "git diff failed", file=sys.stderr)
            return 2
        changed = parse_unified_diff(p.stdout)
    relevant, violations = lg.check(changed)
    if a.json:
        print(json.dumps({"ok": not violations, "violations": violations, "decisions": [d.summary() for d in relevant]}, indent=2))
        return 1 if violations else 0
    for v in violations:
        print(f"{_c('31', 'VIOLATION')}  {v['file']}: decision {v['decision']} ({v['title']}) forbids `{v['rule']}`\n           + {v['line']}")
    if relevant and not a.quiet:
        print(("\n" if violations else "") + f"{len(relevant)} decision(s) apply to this change:")
        for d in relevant:
            print(f"  {d.id:>4}  {d.title}")
    if not relevant and not violations and not a.quiet:
        print("no recorded decisions apply to these files")
    return 1 if violations else 0


def cmd_lint(a) -> int:
    problems = Ledger(_root(a), a.dir).lint()
    for p in problems:
        print(p)
    print(f"{len(problems)} problem(s)" if problems else "ok")
    return 1 if problems else 0


def cmd_serve(a) -> int:
    return serve(_root(a), a.dir, a.allow_accept)


def cmd_install(a) -> int:
    root = _root(a)
    entry = {"command": "ledger", "args": ["serve", "--root", str(root)]}
    targets = {
        "claude": (root / ".mcp.json", "mcpServers"),
        "cursor": (root / ".cursor" / "mcp.json", "mcpServers"),
        "gemini": (root / ".gemini" / "settings.json", "mcpServers"),
        "vscode": (root / ".vscode" / "mcp.json", "servers"),
    }
    path, key = targets[a.agent]
    data = json.loads(path.read_text()) if path.exists() and path.read_text().strip() else {}
    data.setdefault(key, {})["decision-ledger"] = entry if a.agent != "vscode" else {"type": "stdio", **entry}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")
    print(f"registered decision-ledger in {path.relative_to(root)}")
    return 0


def _safe_console() -> None:
    """Windows consoles and CI pipes may not be UTF-8; never crash on a symbol."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and (stream.encoding or "").lower().replace("-", "") != "utf8":
            stream.reconfigure(errors="replace")


def main(argv: list[str] | None = None) -> int:
    _safe_console()
    p = argparse.ArgumentParser(prog="ledger", description="Architecture decisions your coding agent actually reads")
    p.add_argument("--version", action="version", version=f"decision-ledger {__version__}")
    p.add_argument("--root", help="repository root (default: git top level)")
    p.add_argument("--dir", default=DEFAULT_DIR, help=f"decisions directory (default {DEFAULT_DIR})")
    sub = p.add_subparsers(dest="cmd", required=True)

    n = sub.add_parser("new", help="record a decision")
    n.add_argument("title")
    n.add_argument("--context")
    n.add_argument("--decision")
    n.add_argument("--consequences")
    n.add_argument("--paths", nargs="*", default=[])
    n.add_argument("--forbid", nargs="*", default=[])
    n.add_argument("--tags", nargs="*", default=[])
    n.add_argument("--status", default="proposed", choices=["proposed", "accepted"])
    n.add_argument("--supersedes", nargs="*", type=int, default=[])
    n.set_defaults(fn=cmd_new)

    ls = sub.add_parser("list", help="list decisions")
    ls.add_argument("--all", action="store_true", help="include superseded/rejected")
    ls.set_defaults(fn=cmd_list)

    f = sub.add_parser("for", help="decisions that apply to a path")
    f.add_argument("path")
    f.add_argument("--all", action="store_true")
    f.set_defaults(fn=cmd_for)

    s = sub.add_parser("search", help="search decisions")
    s.add_argument("query", nargs="+")
    s.add_argument("-n", type=int, default=5)
    s.set_defaults(fn=cmd_search)

    c = sub.add_parser("check", help="check a change against decisions")
    c.add_argument("paths", nargs="*")
    c.add_argument("--staged", action="store_true", help="check staged changes (pre-commit)")
    c.add_argument("--diff", help="unified diff file, or - for stdin")
    c.add_argument("--json", action="store_true")
    c.add_argument("-q", "--quiet", action="store_true")
    c.set_defaults(fn=cmd_check)

    li = sub.add_parser("lint", help="find broken or stale decisions")
    li.set_defaults(fn=cmd_lint)

    sv = sub.add_parser("serve", help="run the MCP server on stdio")
    sv.add_argument("--allow-accept", action="store_true", help="let the agent record decisions as accepted")
    sv.set_defaults(fn=cmd_serve)

    ins = sub.add_parser("install", help="register the MCP server for an agent")
    ins.add_argument("agent", choices=["claude", "cursor", "gemini", "vscode"])
    ins.set_defaults(fn=cmd_install)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
