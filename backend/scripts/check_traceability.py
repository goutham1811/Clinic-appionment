"""Fail when a P0 requirement ID in docs/plan.md Appendix A has no test.

Reads the ID tables in sections A.3 to A.7 (rows like ``| AUTH-01 | P0 | ...``). An ID counts as
covered when it appears in a test file as: a function or class name (``test_auth_01_...``, matched
without regard to case or ``-`` versus ``_``), a docstring (module, class or function), or, for
JavaScript specs, a ``test(...)`` / ``describe(...)`` title. Comments and plain strings do not
count.

P0 IDs that had no test when this check was added are listed in ``traceability_known_gaps.txt``
beside this script. They do not fail the check, but a P0 ID missing from both the tests and that
file does, and so does a listed ID that now has a test (remove it from the file).

Usage: python backend/scripts/check_traceability.py [--all] [--repo PATH]
Exit 1 on a new P0 gap. ``--all`` also lists P1 and P2 gaps (they never fail the check).
Standard library only.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

ID = r"[A-Z][A-Z0-9]*-\d{2,3}"
ROW = re.compile(rf"^\|\s*({ID})\s*\|\s*(P[012])\s*\|")
SECTION = re.compile(r"^###\s+A\.(\d+)\s")
FIRST_SECTION, LAST_SECTION = 3, 7
TEST_DIRS = ("backend/tests", "assistant/tests", "frontend/e2e", "evals")
JS_TITLE = re.compile(r"""\b(?:test|it|describe)(?:\.\w+)*\s*\(\s*(["'`])(.*?)\1""", re.S)


def parse_requirements(plan: str) -> dict[str, str]:
    """Map each ID in sections A.3 to A.7 to its priority."""
    found: dict[str, str] = {}
    section = None
    for line in plan.splitlines():
        m = SECTION.match(line)
        if m:
            section = int(m.group(1))
            continue
        if line.startswith("## "):
            section = None
        if section is None or not FIRST_SECTION <= section <= LAST_SECTION:
            continue
        row = ROW.match(line)
        if row:
            found[row.group(1)] = row.group(2)
    return found


def _normalise(text: str) -> str:
    return text.upper().replace("_", "-")


def _py_texts(source: str) -> list[str]:
    tree = ast.parse(source)
    texts = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            doc = ast.get_docstring(node)
            if doc:
                texts.append(doc)
            if not isinstance(node, ast.Module):
                texts.append(node.name)
    return texts


def _ids_in(text: str, known: set[str]) -> set[str]:
    wanted = {re.sub(r"-", "[-_]", i): i for i in known}
    hits = set()
    for pattern, original in wanted.items():
        if re.search(rf"(?<![A-Z0-9]){pattern}(?!\d)", text, re.I):
            hits.add(original)
    return hits


def covered_ids(repo: Path, known: set[str]) -> dict[str, list[str]]:
    """Map each covered ID to the files that name it."""
    where: dict[str, list[str]] = {}
    for rel in TEST_DIRS:
        base = repo / rel
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if "node_modules" in path.parts or not path.is_file():
                continue
            if path.suffix == ".py":
                texts = _py_texts(path.read_text(encoding="utf-8"))
            elif path.suffix == ".js":
                texts = [m.group(2) for m in JS_TITLE.finditer(path.read_text(encoding="utf-8"))]
            else:
                continue
            for i in _ids_in(_normalise("\n".join(texts)), known):
                where.setdefault(i, []).append(str(path.relative_to(repo)))
    return where


def read_known_gaps(repo: Path) -> set[str]:
    path = repo / "backend" / "scripts" / "traceability_known_gaps.txt"
    if not path.is_file():
        return set()
    lines = (ln.split("#")[0].strip() for ln in path.read_text(encoding="utf-8").splitlines())
    return {ln for ln in lines if ln}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--all", action="store_true", help="also list P1 and P2 gaps")
    args = parser.parse_args(argv)

    reqs = parse_requirements((args.repo / "docs" / "plan.md").read_text(encoding="utf-8"))
    if not reqs:
        print("No requirement IDs found in docs/plan.md A.3 to A.7", file=sys.stderr)
        return 2
    where = covered_ids(args.repo, set(reqs))
    missing = {
        p: sorted(i for i, q in reqs.items() if q == p and i not in where)
        for p in ("P0", "P1", "P2")
    }
    total = {p: sum(1 for q in reqs.values() if q == p) for p in missing}
    for p in ("P0", "P1", "P2"):
        print(f"{p}: {total[p] - len(missing[p])}/{total[p]} have a test")
    known = read_known_gaps(args.repo)
    new_gaps = [i for i in missing["P0"] if i not in known]
    stale = sorted(i for i in known if i in where or reqs.get(i) != "P0")
    for p in ("P0", "P1", "P2") if args.all else ("P0",):
        if missing[p]:
            print(f"\n{p} IDs with no test ({len(missing[p])}):")
            print("  " + ", ".join(missing[p]))
    if new_gaps:
        print(f"\nFAIL: P0 IDs with no test and not in the known-gaps file: {', '.join(new_gaps)}")
    if stale:
        print(f"\nFAIL: known-gaps entries that now have a test or are not P0: {', '.join(stale)}")
        print("Remove them from backend/scripts/traceability_known_gaps.txt.")
    return 1 if new_gaps or stale else 0


if __name__ == "__main__":
    sys.exit(main())
