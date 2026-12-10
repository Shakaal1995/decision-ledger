"""Decisions as Markdown files, and the logic to apply them to code.

A decision lives in `docs/decisions/NNNN-short-title.md`:

    ---
    id: 7
    title: Use the Fetch wrapper, not axios
    status: accepted            # proposed | accepted | superseded | deprecated | rejected
    date: 2026-03-02
    paths: ["web/src/**/*.ts", "web/src/**/*.tsx"]
    forbid: ["from 'axios'", "require('axios')"]
    tags: [http, frontend]
    supersedes: [3]
    ---
    ## Context
    ...
    ## Decision
    ...
    ## Consequences
    ...

`paths` says where the decision applies. `forbid` lists literal strings (or
`re:` regexes) that must not appear in *added* lines of a change to those
paths. That's what lets an agent, or a pre-commit hook, catch a change that
quietly undoes a decision.
"""

from __future__ import annotations

import fnmatch
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

STATUSES = ("proposed", "accepted", "superseded", "deprecated", "rejected")
ACTIVE = ("accepted",)
DEFAULT_DIR = "docs/decisions"


@dataclass
class Decision:
    id: int
    title: str
    status: str
    path: Path
    date: str = ""
    paths: list[str] = field(default_factory=list)
    forbid: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    supersedes: list[int] = field(default_factory=list)
    superseded_by: int | None = None
    body: str = ""

    @property
    def active(self) -> bool:
        return self.status in ACTIVE

    def section(self, name: str) -> str:
        m = re.search(rf"^##\s+{re.escape(name)}\s*$(.*?)(?=^##\s|\Z)", self.body, re.M | re.S | re.I)
        return m.group(1).strip() if m else ""

    def summary(self) -> dict:
        return {
            "id": self.id, "title": self.title, "status": self.status, "date": self.date, "paths": self.paths,
            "tags": self.tags, "file": str(self.path), "decision": self.section("Decision")[:1200],
            "forbid": self.forbid,
        }


# ------------------------------------------------------------------ parsing

def _scalar(v: str):
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [_scalar(x) for x in _split_list(inner)]
    if v.startswith('"') and v.endswith('"') and len(v) >= 2:
        # YAML double-quoted: backslash escapes
        return re.sub(r'\\(["\\/nt])', lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), v[1:-1])
    if v.startswith("'") and v.endswith("'") and len(v) >= 2:
        return v[1:-1].replace("''", "'")
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if v.lower() in ("null", "~", ""):
        return None
    return v


def _split_list(s: str) -> list[str]:
    out, cur, q = [], "", None
    escaped = False
    for ch in s:
        if q:
            cur += ch
            if escaped:
                escaped = False
            elif ch == "\\" and q == '"':
                escaped = True
            elif ch == q:
                q = None
        elif ch in "\"'":
            q = ch
            cur += ch
        elif ch == ",":
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return out


def parse_frontmatter(text: str) -> tuple[dict, str]:
    m = re.match(r"\A---\s*\n(.*?)\n---\s*\n?", text, re.S)
    if not m:
        return {}, text
    data: dict = {}
    key = None
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith((" ", "\t")) and line.strip().startswith("- ") and key:
            data.setdefault(key, [])
            if isinstance(data[key], list):
                data[key].append(_scalar(line.strip()[2:]))
            continue
        if ":" in line:
            key, _, val = line.partition(":")
            key = key.strip()
            val = re.sub(r"\s+#.*$", "", val) if not val.strip().startswith(("'", '"', "[")) else val
            data[key] = _scalar(val) if val.strip() else []
    return data, text[m.end():]


def _as_list(v) -> list:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def load_file(path: Path) -> Decision:
    meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
    num = meta.get("id")
    if not isinstance(num, int):
        m = re.match(r"(\d+)", path.name)
        num = int(m.group(1)) if m else 0
    title = str(meta.get("title") or "")
    if not title:
        h = re.search(r"^#\s+(.+)$", body, re.M)
        title = h.group(1).strip() if h else path.stem
    return Decision(
        id=num, title=title, status=str(meta.get("status") or "proposed").lower(), path=path,
        date=str(meta.get("date") or ""), paths=[str(x) for x in _as_list(meta.get("paths"))],
        forbid=[str(x) for x in _as_list(meta.get("forbid"))], tags=[str(x) for x in _as_list(meta.get("tags"))],
        supersedes=[int(x) for x in _as_list(meta.get("supersedes")) if str(x).isdigit()],
        superseded_by=meta.get("superseded_by") if isinstance(meta.get("superseded_by"), int) else None, body=body,
    )


class Ledger:
    def __init__(self, root: Path, directory: str = DEFAULT_DIR):
        self.root = root.resolve()
        self.dir = self.root / directory
        self.decisions: list[Decision] = []
        self.reload()

    def reload(self) -> None:
        self.decisions = []
        if self.dir.is_dir():
            for p in sorted(self.dir.glob("*.md")):
                if p.name.lower() in ("readme.md", "index.md", "template.md"):
                    continue
                self.decisions.append(load_file(p))
        # an accepted decision listed in another's `supersedes` is superseded
        by_id = {d.id: d for d in self.decisions}
        for d in self.decisions:
            if d.status == "accepted":
                for old in d.supersedes:
                    if old in by_id and by_id[old].status == "accepted":
                        by_id[old].status = "superseded"
                        by_id[old].superseded_by = d.id

    def get(self, num: int) -> Decision | None:
        return next((d for d in self.decisions if d.id == num), None)

    # -------------------------------------------------------------- matching

    def for_path(self, path: str, include_inactive: bool = False) -> list[Decision]:
        rel = self._rel(path)
        return [d for d in self.decisions if (include_inactive or d.active) and any(glob_match(rel, g) for g in d.paths)]

    def _rel(self, path: str) -> str:
        p = Path(path)
        if p.is_absolute():
            try:
                p = p.resolve().relative_to(self.root)
            except ValueError:
                pass
        return p.as_posix().lstrip("./")

    # -------------------------------------------------------------- search

    def search(self, query: str, limit: int = 5, include_inactive: bool = False) -> list[tuple[Decision, float]]:
        docs = [d for d in self.decisions if include_inactive or d.status != "rejected"]
        if not docs:
            return []
        tok = lambda s: [w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 1]  # noqa: E731
        corpus = [tok(f"{d.title} {d.title} {' '.join(d.tags)} {d.body}") for d in docs]
        avg = sum(map(len, corpus)) / len(corpus) or 1
        df = Counter(w for c in corpus for w in set(c))
        q = tok(query)
        scored = []
        for d, c in zip(docs, corpus, strict=True):
            tf = Counter(c)
            s = 0.0
            for w in q:
                if w not in tf:
                    continue
                idf = math.log(1 + (len(docs) - df[w] + 0.5) / (df[w] + 0.5))
                s += idf * tf[w] * 2.2 / (tf[w] + 1.2 * (0.25 + 0.75 * len(c) / avg))
            if s > 0:
                scored.append((d, round(s * (1.0 if d.active else 0.6), 3)))
        return sorted(scored, key=lambda x: -x[1])[:limit]

    # -------------------------------------------------------------- checking

    def check(self, changed: dict[str, list[str]]) -> tuple[list[Decision], list[dict]]:
        """`changed` maps file path -> added lines (empty list if unknown).
        Returns relevant active decisions and violations of their `forbid` rules."""
        relevant: dict[int, Decision] = {}
        violations = []
        for path, added in changed.items():
            for d in self.for_path(path):
                relevant[d.id] = d
                for rule in d.forbid:
                    try:
                        rx = re.compile(rule[3:]) if rule.startswith("re:") else None
                    except re.error:
                        continue  # reported by `ledger lint`
                    for n, line in enumerate(added, 1):
                        if (rx and rx.search(line)) or (not rx and rule in line):
                            violations.append({"decision": d.id, "title": d.title, "file": path, "rule": rule,
                                               "line": line.strip()[:200], "added_line_no": n})
        return sorted(relevant.values(), key=lambda d: d.id), violations

    # -------------------------------------------------------------- writing

    def next_id(self) -> int:
        return max((d.id for d in self.decisions), default=0) + 1

    def record(self, title: str, context: str, decision: str, consequences: str = "", paths: list[str] | None = None,
               forbid: list[str] | None = None, tags: list[str] | None = None, status: str = "proposed",
               supersedes: list[int] | None = None, alternatives: str = "") -> Decision:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        if not title.strip() or not decision.strip():
            raise ValueError("title and decision are required")
        num = self.next_id()
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "decision"
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / f"{num:04d}-{slug}.md"

        def lst(xs):
            return "[" + ", ".join('"' + x.replace('"', '\\"') + '"' for x in xs) + "]"

        fm = [f"id: {num}", f'title: "{title.strip()}"', f"status: {status}", f"date: {date.today().isoformat()}",
              f"paths: {lst(paths or [])}", f"tags: {lst(tags or [])}"]
        if forbid:
            fm.append(f"forbid: {lst(forbid)}")
        if supersedes:
            fm.append(f"supersedes: [{', '.join(map(str, supersedes))}]")
        body = f"## Context\n\n{context.strip()}\n\n## Decision\n\n{decision.strip()}\n"
        if alternatives.strip():
            body += f"\n## Alternatives considered\n\n{alternatives.strip()}\n"
        body += f"\n## Consequences\n\n{consequences.strip() or '_To be filled in._'}\n"
        path.write_text("---\n" + "\n".join(fm) + "\n---\n\n" + body, encoding="utf-8")
        self.reload()
        return self.get(num)  # type: ignore[return-value]

    # -------------------------------------------------------------- lint

    def lint(self) -> list[str]:
        problems = []
        ids = Counter(d.id for d in self.decisions)
        files: list[str] | None = None
        for d in self.decisions:
            where = d.path.relative_to(self.root).as_posix()
            if ids[d.id] > 1:
                problems.append(f"{where}: duplicate id {d.id}")
            if d.status not in STATUSES:
                problems.append(f"{where}: unknown status `{d.status}`")
            if not d.section("Decision"):
                problems.append(f"{where}: no `## Decision` section")
            for s in d.supersedes:
                if not self.get(s):
                    problems.append(f"{where}: supersedes {s}, which doesn't exist")
            for rule in d.forbid:
                if rule.startswith("re:"):
                    try:
                        re.compile(rule[3:])
                    except re.error as e:
                        problems.append(f"{where}: bad forbid regex {rule!r}: {e}")
            if d.forbid and not d.paths:
                problems.append(f"{where}: has `forbid` rules but no `paths`, so they never apply")
            if d.active and d.paths:
                if files is None:
                    files = [p.relative_to(self.root).as_posix() for p in self.root.rglob("*")
                             if p.is_file() and ".git" not in p.parts and "node_modules" not in p.parts]
                for g in d.paths:
                    if not any(glob_match(f, g) for f in files):
                        problems.append(f"{where}: path `{g}` matches no files (moved or renamed?)")
        return problems


def glob_match(path: str, pattern: str) -> bool:
    """fnmatch with `**` meaning any number of directories (including none)."""
    pattern = pattern.lstrip("./")
    if fnmatch.fnmatch(path, pattern):
        return True
    if "**/" in pattern and fnmatch.fnmatch(path, pattern.replace("**/", "")):
        return True
    if pattern.endswith("/**") and (path == pattern[:-3] or path.startswith(pattern[:-2])):
        return True
    if "/" not in pattern:
        return fnmatch.fnmatch(path.rsplit("/", 1)[-1], pattern)
    return False


# ------------------------------------------------------------------ diffs

def parse_unified_diff(diff: str) -> dict[str, list[str]]:
    """file -> added lines, from `git diff` output."""
    out: dict[str, list[str]] = {}
    cur = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            name = line[4:].strip()
            if name == "/dev/null":
                cur = None
                continue
            cur = name[2:] if name.startswith(("b/", "a/")) else name
            out.setdefault(cur, [])
        elif line.startswith("diff --git "):
            m = re.match(r"diff --git a/(.+) b/(.+)$", line)
            if m:
                out.setdefault(m.group(2), [])
        elif cur and line.startswith("+") and not line.startswith("+++"):
            out[cur].append(line[1:])
    return out
