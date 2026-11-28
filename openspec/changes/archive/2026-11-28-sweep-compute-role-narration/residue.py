"""Task 11.2 of the sweep: file every remaining bare / quoted / shorthand codename line under a class of design.md §3.

usage (repository root): python -I <this file> [--md OUT]
Prints the count per class and every line no rule files; with --md writes the class lists of residue.md.
The occurrence rules are those of narration_count.py beside this file; judgements made by reading a line in its
page are in residue-manual.tsv (path, substring of the line, class, how it was judged).
"""
from __future__ import annotations

import ast
import importlib.util
import io
import re
import subprocess
import sys
import tokenize
from collections import Counter, defaultdict
from pathlib import Path

argv = sys.argv[1:]
HERE = Path(__file__).resolve().parent
ROOT = Path(".")
spec = importlib.util.spec_from_file_location("nc", HERE / "narration_count.py")
nc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nc)

RETIRED = re.compile(r"the retired node-22 host|retired node-22 host|原 node-22 主机|retired host|rollback archive")
RETIRED_FACT = re.compile(r":55433|3\.12\.7|210\.77\.77\.22|#1831")
DATE = re.compile(r"20\d\d-\d\d-\d\d|20\d\d[01]\d[0-3]\d\d\d\b")
CLASSES = [
    ("value", "A persisted or compared value"),
    ("defines", "A sentence that defines the codename or mentions the word"),
    ("test-input", "A test's own input, expected value or pinned text"),
    ("migration", "Text of an applied migration"),
    ("gate", "The topology gate's match vocabulary (also where a finding text lists the names it matches) and the "
     "synthetic sentences its tests feed it"),
    ("retired", "A statement about the retired host"),
    ("dated", "A dated observation inside a live page"),
    ("not-current", "A page whose opening declares the whole document not current"),
    ("scenario-title", "A scenario title (a key of the spec tooling)"),
    ("retired-title", "A requirement title about the retired host or its database"),
    ("non-goal", "Left by the umbrella's Non-Goals"),
]
NOT_CURRENT = ("docs/runbooks/two-node-deployment-overview.md", "docs/runbooks/forcing-copyback-backfill.md")
NON_GOAL = ("docs/governance/GOVERNANCE_8_FINAL_EVIDENCE_MAP.md",)
VALUE_FILES = {
    "schemas/examples/timeseries_compression_live_evidence.example.json",
    "schemas/timeseries_compression_live_evidence.schema.json",
    "config/calibration_overrides.yaml",
}
# (path, substring of the line) -> class: judged by reading the line in its page.
MANUAL: list[tuple[str, str, str]] = []
MANUAL_FILE = HERE / "residue-manual.tsv"
if MANUAL_FILE.exists():
    for row in MANUAL_FILE.read_text().splitlines():
        if row.strip() and not row.startswith("#"):
            p, sub, cls = row.split("\t")[:3]
            MANUAL.append((p, sub, cls))


def classify(path: str, n: int, line: str, lines: list[str], where: str) -> str | None:
    s = line.strip()
    for p, sub, cls in MANUAL:
        if p == path and sub in line:
            return cls
    if path in NON_GOAL:
        return "non-goal"
    if path.startswith("db/migrations/"):
        return "migration"
    if path.startswith("openspec/specs/") and s.startswith("#### Scenario:"):
        return "scenario-title"
    if path.startswith("openspec/specs/") and s.startswith("### Requirement:"):
        return "retired-title"
    if path in NOT_CURRENT:
        return "not-current"
    if path.startswith("scripts/governance/entropy_audit/"):
        return "retired" if RETIRED.search(line) and where in ("docstring", "comment") else "gate"
    if path.startswith("tests/"):
        if where == "string":
            gate = path.startswith("tests/test_entropy_audit_") or path == "tests/entropy_audit_helpers.py"
            return "gate" if gate else "test-input"
        if RETIRED.search(line):
            return "retired"
        return None
    if path in VALUE_FILES or re.search(r'"node22": (0|\{)', line):
        return "value"
    if RETIRED.search(line):
        return "retired"
    if RETIRED_FACT.search(line):
        return "retired"
    ctx = "\n".join(lines[max(0, n - 4): n + 2])
    if DATE.search(line):
        return "dated"
    if DATE.search(ctx) and path.endswith(".md"):
        return "dated?"
    return None


def py_where(text: str):
    kinds: dict[int, str] = {}
    doc: set[int] = set()
    try:
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
                f = node.body[0]
                if isinstance(f, ast.Expr) and isinstance(f.value, ast.Constant) and isinstance(f.value.value, str):
                    doc.update(range(f.lineno, f.end_lineno + 1))
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                kinds.setdefault(tok.start[0], "comment")
            elif tok.type == tokenize.STRING:
                for ln in range(tok.start[0], tok.end[0] + 1):
                    kinds[ln] = "docstring" if ln in doc else "string"
    except (SyntaxError, tokenize.TokenError, IndentationError):
        pass
    return kinds


def main() -> int:
    listed = subprocess.run(["git", "ls-files", "-z"], check=True, capture_output=True, text=True, cwd=ROOT).stdout
    out: dict[str, list[tuple[str, int, str, str]]] = defaultdict(list)
    counts: Counter[str] = Counter()
    for path in filter(None, listed.split("\0")):
        if path.startswith(nc.OWN_DIR) or path.startswith(nc.HISTORY):
            continue
        try:
            text = (ROOT / path).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        lines = text.splitlines()
        kinds = py_where(text) if path.endswith(".py") else {}
        for n, line in enumerate(lines, 1):
            found = list(nc.occurrences(line))
            short = bool(nc.SHORTHAND.search(line))
            strongest = max((c for c, _ in found), key=nc.RANK.__getitem__) if found else None
            if strongest == "quoted" and not short:
                cls = "defines"
                kind = "quoted"
            elif strongest == "bare" or short:
                kind = "bare" if strongest == "bare" else "shorthand"
                where = kinds.get(n, "code") if path.endswith(".py") else "nonpy"
                cls = classify(path, n, line, lines, where) or "UNCLASSIFIED"
            else:
                continue
            counts[cls, kind] += 1
            out[cls].append((path, n, kind, line.strip()))
    for (cls, kind), v in sorted(counts.items()):
        print(f"{cls:<16}{kind:<10}{v}")
    print("total", sum(counts.values()))
    for cls in ("UNCLASSIFIED", "dated?"):
        for path, n, _kind, s in out.get(cls, []):
            print(f"{cls}\t{path}:{n}\t{s[:200]}")
    if "--md" in argv:
        dest = Path(argv[argv.index("--md") + 1])
        parts = []
        for key, title in CLASSES:
            rows = out.get(key, [])
            if not rows:
                continue
            parts.append(f"## {title} ({len(rows)})\n")
            byfile: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
            for path, n, kind, s in rows:
                byfile[path].append((n, kind, s))
            for path, items in byfile.items():
                parts.append(f"`{path}`\n")
                for n, kind, s in items:
                    text = s.replace("|", "\\|")
                    text = text if len(text) <= 150 else text[:147] + "..."
                    text = text.replace('\\|', '|').replace('`', chr(39))
                    mark = " (shorthand)" if kind == "shorthand" else " (quoted)" if kind == "quoted" else ""
                    parts.append(f"- {n}{mark}: `{text}`")
                parts.append("")
        dest.write_text("\n".join(parts) + "\n")
    return 0


raise SystemExit(main())
