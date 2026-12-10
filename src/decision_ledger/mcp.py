"""MCP server over stdio (newline-delimited JSON-RPC 2.0), standard library only.

Tools exposed to the agent:

  decisions_for_path   accepted decisions that apply to a file
  search_decisions     find decisions by topic
  get_decision         full text of one decision
  check_change         given changed files (and optionally a unified diff),
                       return the decisions involved and any `forbid` violations
  record_decision      write a new decision (status "proposed" by default,
                       so a human accepts it)

Each decision is also exposed as a resource (decision://<id>).
"""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

from . import __version__
from .ledger import Ledger, parse_unified_diff

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

INSTRUCTIONS = (
    "This project records architecture decisions. Before changing a file, call decisions_for_path for it "
    "(or check_change for several files) and follow any accepted decision that applies. If you need to go "
    "against one, say so to the user instead of silently working around it. When the user makes a lasting "
    "technical choice, offer to record it with record_decision."
)

TOOLS = [
    {
        "name": "decisions_for_path",
        "description": "Accepted architecture decisions that apply to a file path. Call this before editing a file.",
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string", "description": "File path, relative to the repo root or absolute"},
            "include_inactive": {"type": "boolean", "default": False},
        }, "required": ["path"]},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "search_decisions",
        "description": "Search recorded decisions by topic, e.g. 'http client', 'database migrations', 'auth tokens'.",
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer", "default": 5, "minimum": 1, "maximum": 20},
        }, "required": ["query"]},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "get_decision",
        "description": "Full text of one decision by number.",
        "inputSchema": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "check_change",
        "description": "Check a planned or finished change against the decisions. Pass the changed file paths, and a unified "
                       "diff if you have one so forbidden patterns in added lines are caught.",
        "inputSchema": {"type": "object", "properties": {
            "paths": {"type": "array", "items": {"type": "string"}},
            "diff": {"type": "string", "description": "unified diff (git diff output)"},
        }},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "record_decision",
        "description": "Record a new architecture decision as a Markdown file. Defaults to status 'proposed' so a human can review it.",
        "inputSchema": {"type": "object", "properties": {
            "title": {"type": "string"}, "context": {"type": "string"}, "decision": {"type": "string"},
            "consequences": {"type": "string"}, "alternatives": {"type": "string"},
            "paths": {"type": "array", "items": {"type": "string"}},
            "forbid": {"type": "array", "items": {"type": "string"}},
            "tags": {"type": "array", "items": {"type": "string"}},
            "status": {"type": "string", "enum": ["proposed", "accepted"], "default": "proposed"},
            "supersedes": {"type": "array", "items": {"type": "integer"}},
        }, "required": ["title", "context", "decision"]},
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
]


def _text(obj, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(obj, indent=2, ensure_ascii=False)}],
            "structuredContent": obj if isinstance(obj, dict) else {"result": obj}, "isError": is_error}


class Server:
    def __init__(self, ledger: Ledger, allow_accept: bool = False):
        self.ledger = ledger
        self.allow_accept = allow_accept

    def call_tool(self, name: str, args: dict) -> dict:
        lg = self.ledger
        lg.reload()  # files may have been edited since the last call
        if name == "decisions_for_path":
            ds = lg.for_path(str(args["path"]), bool(args.get("include_inactive")))
            return _text({"path": args["path"], "decisions": [d.summary() for d in ds],
                          "note": "no recorded decisions apply" if not ds else "follow these, or tell the user why not"})
        if name == "search_decisions":
            hits = lg.search(str(args["query"]), int(args.get("limit", 5)))
            return _text({"query": args["query"], "results": [{**d.summary(), "score": s} for d, s in hits]})
        if name == "get_decision":
            d = lg.get(int(args["id"]))
            if not d:
                return _text({"error": f"no decision {args['id']}"}, True)
            return _text({**d.summary(), "body": d.body, "superseded_by": d.superseded_by})
        if name == "check_change":
            changed = parse_unified_diff(args["diff"]) if args.get("diff") else {}
            for p in args.get("paths") or []:
                changed.setdefault(str(p), [])
            if not changed:
                return _text({"error": "pass `paths` and/or `diff`"}, True)
            relevant, violations = lg.check(changed)
            return _text({"ok": not violations, "violations": violations, "decisions": [d.summary() for d in relevant]},
                         is_error=False)
        if name == "record_decision":
            status = args.get("status", "proposed")
            if status == "accepted" and not self.allow_accept:
                status = "proposed"  # an agent can propose; a human accepts (unless the server was started with --allow-accept)
            d = lg.record(args["title"], args["context"], args["decision"], args.get("consequences", ""), args.get("paths"),
                          args.get("forbid"), args.get("tags"), status, args.get("supersedes"), args.get("alternatives", ""))
            return _text({"recorded": d.summary(), "status": d.status,
                          "note": "saved as proposed; ask the user to review and set status: accepted" if d.status == "proposed" else ""})
        raise KeyError(name)

    def handle(self, msg: dict) -> dict | None:
        mid = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params") or {}

        def ok(result):
            return {"jsonrpc": "2.0", "id": mid, "result": result}

        def err(code, message):
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}

        if mid is None:
            return None  # notification (initialized, cancelled, ...)
        try:
            if method == "initialize":
                asked = params.get("protocolVersion")
                return ok({
                    "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                    "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
                    "serverInfo": {"name": "decision-ledger", "version": __version__},
                    "instructions": INSTRUCTIONS,
                })
            if method == "ping":
                return ok({})
            if method == "tools/list":
                return ok({"tools": TOOLS})
            if method == "tools/call":
                name = params.get("name")
                if name not in {t["name"] for t in TOOLS}:
                    return err(-32602, f"unknown tool {name}")
                try:
                    return ok(self.call_tool(name, params.get("arguments") or {}))
                except (KeyError, ValueError, TypeError) as e:
                    return ok(_text({"error": f"bad arguments: {e}"}, True))
            if method == "resources/list":
                self.ledger.reload()
                return ok({"resources": [{"uri": f"decision://{d.id}", "name": f"{d.id:04d} {d.title}", "mimeType": "text/markdown",
                                          "description": f"{d.status}; applies to {', '.join(d.paths) or 'the whole project'}"}
                                         for d in self.ledger.decisions]})
            if method == "resources/read":
                uri = params.get("uri", "")
                d = self.ledger.get(int(uri.split("://", 1)[1])) if uri.startswith("decision://") and uri[11:].isdigit() else None
                if not d:
                    return err(-32602, f"unknown resource {uri}")
                return ok({"contents": [{"uri": uri, "mimeType": "text/markdown", "text": d.path.read_text(encoding="utf-8")}]})
            return err(-32601, f"method not found: {method}")
        except Exception as e:  # never let one bad request kill the server
            traceback.print_exc(file=sys.stderr)
            return err(-32603, f"internal error: {e}")


def serve(root: Path, directory: str, allow_accept: bool = False) -> int:
    server = Server(Ledger(root, directory), allow_accept)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
            sys.stdout.flush()
            continue
        batch = msg if isinstance(msg, list) else [msg]
        replies = [r for r in (server.handle(m) for m in batch if isinstance(m, dict)) if r is not None]
        if replies:
            sys.stdout.write(json.dumps(replies if isinstance(msg, list) else replies[0], ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
