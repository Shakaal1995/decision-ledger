import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from decision_ledger.cli import main
from decision_ledger.ledger import Ledger, glob_match, parse_frontmatter, parse_unified_diff
from decision_ledger.mcp import TOOLS, Server

EXAMPLES = Path(__file__).parent.parent / "examples"
SRC = Path(__file__).parent.parent / "src"


@pytest.fixture
def repo(tmp_path):
    shutil.copytree(EXAMPLES, tmp_path / "r")
    return tmp_path / "r"


# ------------------------------------------------------------------ parsing

def test_frontmatter_types_and_escapes():
    meta, body = parse_frontmatter('---\nid: 7\ntitle: "A \\"quoted\\" title"\npaths: ["a/**", \'b/*.py\']\n'
                                   'forbid:\n  - "re:\\\\bx\\\\("\n  - plain\nstatus: accepted  # note\n---\n## Decision\nX\n')
    assert meta["id"] == 7 and meta["title"] == 'A "quoted" title'
    assert meta["paths"] == ["a/**", "b/*.py"]
    assert meta["forbid"] == [r"re:\bx\(", "plain"]
    assert meta["status"] == "accepted"
    assert body.startswith("## Decision")


@pytest.mark.parametrize("path,pattern,ok", [
    ("web/src/a.ts", "web/src/**/*.ts", True),
    ("web/src/x/y/a.ts", "web/src/**/*.ts", True),
    ("web/lib/a.ts", "web/src/**/*.ts", False),
    ("jobs/nightly.py", "jobs/**", True),
    ("jobs", "jobs/**", True),
    ("deep/dir/Dockerfile", "Dockerfile", True),
    ("web/src/a/b.ts", "web/src/*.ts", True),  # fnmatch's * crosses directories; documented in the README
])
def test_glob(path, pattern, ok):
    assert glob_match(path, pattern) is ok


def test_load_and_supersede(repo):
    lg = Ledger(repo)
    assert [d.id for d in lg.decisions] == [1, 2, 3]
    assert lg.get(3).status == "rejected"
    d = lg.record("Use pg_cron instead", "ctx", "dec", status="accepted", supersedes=[2], paths=["jobs/**"])
    assert d.id == 4
    assert lg.get(2).status == "superseded" and lg.get(2).superseded_by == 4
    assert [x.id for x in lg.for_path("jobs/nightly.py")] == [4]


def test_for_path_relative_and_absolute(repo):
    lg = Ledger(repo)
    assert [d.id for d in lg.for_path("web/src/api/client.ts")] == [1]
    assert [d.id for d in lg.for_path(str(repo / "web/src/api/client.ts"))] == [1]
    assert lg.for_path("README.md") == []
    assert [d.id for d in lg.for_path("jobs/x.py", include_inactive=True)] == [2, 3]


def test_search_ranks_relevant_first(repo):
    hits = Ledger(repo).search("http client axios")
    assert hits[0][0].id == 1
    hits = Ledger(repo).search("job lock")
    assert hits[0][0].id == 2  # accepted beats the rejected Redis one
    assert Ledger(repo).search("kubernetes") == []


DIFF = """diff --git a/web/src/pages/cart.tsx b/web/src/pages/cart.tsx
--- a/web/src/pages/cart.tsx
+++ b/web/src/pages/cart.tsx
@@ -1,2 +1,4 @@
+import axios from 'axios'
 const x = 1
+const r = await fetch("https://api.shop.test/cart")
+const ok = await request('/cart')
diff --git a/jobs/nightly.py b/jobs/nightly.py
--- a/jobs/nightly.py
+++ b/jobs/nightly.py
@@ -3,0 +4 @@
+    time.sleep(30)
diff --git a/old.txt b/old.txt
--- a/old.txt
+++ /dev/null
@@ -1 +0,0 @@
-gone
"""


def test_parse_unified_diff():
    d = parse_unified_diff(DIFF)
    assert d["web/src/pages/cart.tsx"][0] == "import axios from 'axios'"
    assert d["jobs/nightly.py"] == ["    time.sleep(30)"]
    assert "old.txt" in d and d["old.txt"] == []


def test_check_finds_violations(repo):
    relevant, violations = Ledger(repo).check(parse_unified_diff(DIFF))
    assert [d.id for d in relevant] == [1, 2]
    rules = sorted(v["rule"] for v in violations)
    assert rules == sorted(["from 'axios'", r"""re:\bfetch\(\s*['"]https?://""", r"re:time\.sleep\(\s*\d{2,}"])
    assert not any("request('/cart')" in v["line"] for v in violations)


def test_record_writes_valid_file(repo):
    lg = Ledger(repo)
    d = lg.record('Title with "quotes"', "Because.", "We do X.", "Y happens.", paths=["src/**"], forbid=["bad("], tags=["t"],
                  alternatives="Z")
    again = Ledger(repo).get(d.id)
    assert again.title == 'Title with "quotes"' and again.forbid == ["bad("] and again.status == "proposed"
    assert again.section("Alternatives considered") == "Z"
    with pytest.raises(ValueError):
        lg.record("", "c", "d")
    with pytest.raises(ValueError):
        lg.record("t", "c", "d", status="maybe")


def test_lint(repo):
    lg = Ledger(repo)
    assert lg.lint() == []
    (repo / "docs/decisions/0009-broken.md").write_text("---\nid: 2\nstatus: weird\nforbid: [\"re:(\"]\nsupersedes: [99]\n"
                                                        "paths: [\"nowhere/**\"]\n---\nno decision section\n")
    problems = "\n".join(Ledger(repo).lint())
    for needle in ("duplicate id 2", "unknown status", "no `## Decision`", "supersedes 99", "bad forbid regex"):
        assert needle in problems


# ------------------------------------------------------------------ MCP

def test_server_tools_in_process(repo):
    s = Server(Ledger(repo))
    r = s.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    assert r["result"]["protocolVersion"] == "2025-06-18" and "instructions" in r["result"]
    assert s.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    names = {t["name"] for t in s.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]}
    assert names == {t["name"] for t in TOOLS}

    def call(name, args):
        return s.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]

    r = call("decisions_for_path", {"path": "web/src/api/client.ts"})
    assert r["structuredContent"]["decisions"][0]["id"] == 1 and not r["isError"]
    r = call("check_change", {"diff": DIFF})
    assert r["structuredContent"]["ok"] is False and len(r["structuredContent"]["violations"]) == 3
    r = call("record_decision", {"title": "Agent idea", "context": "c", "decision": "d", "status": "accepted"})
    assert r["structuredContent"]["status"] == "proposed"  # agents can't accept by default
    r = call("get_decision", {"id": 999})
    assert r["isError"]
    r = call("check_change", {})
    assert r["isError"]
    assert s.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope"}})["error"]["code"] == -32602
    assert s.handle({"jsonrpc": "2.0", "id": 5, "method": "nope"})["error"]["code"] == -32601
    res = s.handle({"jsonrpc": "2.0", "id": 6, "method": "resources/list"})["result"]["resources"]
    assert res[0]["uri"] == "decision://1"
    txt = s.handle({"jsonrpc": "2.0", "id": 7, "method": "resources/read", "params": {"uri": "decision://2"}})["result"]["contents"][0]["text"]
    assert "advisory lock" in txt


def test_server_allow_accept(repo):
    s = Server(Ledger(repo), allow_accept=True)
    r = s.call_tool("record_decision", {"title": "T", "context": "c", "decision": "d", "status": "accepted"})
    assert r["structuredContent"]["status"] == "accepted"


def test_mcp_over_stdio_subprocess(repo):
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                                                       "clientInfo": {"name": "t", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "search_decisions", "arguments": {"query": "axios"}}},
        "not json",
        [{"jsonrpc": "2.0", "id": 3, "method": "ping"}, {"jsonrpc": "2.0", "id": 4, "method": "tools/list"}],
    ]
    stdin = "\n".join(m if isinstance(m, str) else json.dumps(m) for m in msgs) + "\n"
    p = subprocess.run([sys.executable, "-m", "decision_ledger", "--root", str(repo), "serve"], input=stdin, capture_output=True,
                       text=True, env={"PYTHONPATH": str(SRC), "PATH": "/usr/bin:/bin"}, timeout=30)
    out = [json.loads(line) for line in p.stdout.splitlines()]
    assert out[0]["result"]["serverInfo"]["name"] == "decision-ledger"
    assert out[1]["result"]["structuredContent"]["results"][0]["id"] == 1
    assert out[2]["error"]["code"] == -32700
    assert isinstance(out[3], list) and out[3][0]["result"] == {} and len(out[3][1]["result"]["tools"]) == 5


# ------------------------------------------------------------------ CLI

def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
                        "PATH": "/usr/bin:/bin", "HOME": str(repo)})


def test_cli_check_staged_as_pre_commit(repo, capsys):
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    (repo / "web/src/pages/cart.tsx").write_text("import axios from 'axios'\n")
    git(repo, "add", "-A")
    assert main(["--root", str(repo), "check", "--staged"]) == 1
    assert "VIOLATION" in capsys.readouterr().out
    (repo / "web/src/pages/cart.tsx").write_text("import { request } from '../api/client'\n")
    git(repo, "add", "-A")
    assert main(["--root", str(repo), "check", "--staged"]) == 0


def test_cli_misc(repo, capsys):
    r = str(repo)
    assert main(["--root", r, "list"]) == 0
    out = capsys.readouterr().out
    assert "advisory lock" in out and "Redis" not in out
    assert main(["--root", r, "list", "--all"]) == 0
    assert "Redis" in capsys.readouterr().out
    assert main(["--root", r, "for", "jobs/nightly.py"]) == 0
    assert "advisory" in capsys.readouterr().out
    assert main(["--root", r, "search", "http"]) == 0
    assert main(["--root", r, "check", "web/src/api/client.ts", "--json"]) == 0
    capsys.readouterr()
    assert main(["--root", r, "new", "Prefer UUIDv7 keys", "--paths", "db/**", "--decision", "Use uuid7()."]) == 0
    assert (repo / "docs/decisions/0004-prefer-uuidv7-keys.md").exists()
    assert main(["--root", r, "lint"]) == 0  # db/** matches nothing, but proposed decisions aren't checked for stale paths
    capsys.readouterr()


def test_cli_install(repo):
    for agent, rel, key in (("claude", ".mcp.json", "mcpServers"), ("cursor", ".cursor/mcp.json", "mcpServers"),
                            ("gemini", ".gemini/settings.json", "mcpServers"), ("vscode", ".vscode/mcp.json", "servers")):
        assert main(["--root", str(repo), "install", agent]) == 0
        data = json.loads((repo / rel).read_text())
        assert data[key]["decision-ledger"]["args"][0] == "serve"
