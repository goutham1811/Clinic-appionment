"""Fail when a P0 requirement ID in docs/plan.md Appendix A has no test.

Reads the ID tables in sections A.3 to A.7 (rows like ``| AUTH-01 | P0 | ...``). An ID counts as
covered only when it is tagged on a single test:

- Python: a ``test_*`` function or method, by its name (``test_auth_01_...``, ``test_auth01_...``),
  its docstring, the ``#`` comment lines directly above its ``def`` or decorators, or the nearest
  section divider above it (a column-0 comment containing ``--``, such as ``# ---- RTE-03``).
- JavaScript or TypeScript specs (.js .jsx .mjs .ts .tsx): the title of a ``test(...)``, ``it(...)``
  or ``describe(...)`` call, or the ``//`` comment lines directly above it.

Module and class docstrings, disclaimers elsewhere and plain strings do not count. A tag may be
written ``AUTH-01``, ``AUTH_01``, ``AUTH01``; as shorthand ``URG_11_and_12``; or as a range
``AUTH-01 to AUTH-04`` / ``test_auth_01_to_04`` (expanded).

P0 IDs that had no test when this check was added are listed in ``traceability_known_gaps.txt``
beside this script. They do not fail the check, but a P0 ID missing from both the tests and that
file does, and so does a listed ID that now has a test or is not a P0 ID (remove it from the file).

Usage: python backend/scripts/check_traceability.py [--all] [--repo PATH]
Exit 1 on a new P0 gap or a stale known-gaps entry, 2 when the plan has no IDs.
``--all`` also lists P1 and P2 gaps (they never fail the check). Standard library only.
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
JS_SUFFIXES = {".js", ".jsx", ".mjs", ".ts", ".tsx"}
JS_CALL = re.compile(
    r"""^[ \t]*(?:test|it|describe)(?:\.\w+)*\s*\(\s*(["'`])(.*?)\1""", re.S | re.M
)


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


def _comment_block_above(lines: list[str], lineno: int, marker: str) -> list[str]:
    """The contiguous comment lines directly above 1-based ``lineno``."""
    out = []
    i = lineno - 2
    while i >= 0 and lines[i].lstrip().startswith(marker):
        out.append(lines[i].lstrip()[len(marker) :])
        i -= 1
    return out


def _py_texts(source: str) -> list[str]:
    """One text per test function: its name, docstring and the comments above it."""
    tree = ast.parse(source)
    lines = source.splitlines()
    # A section divider is a comment at column 0 such as ``# ---- RTE-03``; its tags apply to the
    # tests below it until the next divider.
    dividers = [(n, ln) for n, ln in enumerate(lines, 1) if ln.startswith("#") and "--" in ln]
    texts = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test"
        ):
            top = min([node.lineno] + [d.lineno for d in node.decorator_list])
            parts = [node.name, ast.get_docstring(node) or ""]
            parts += _comment_block_above(lines, top, "#")
            parts += [ln for n, ln in dividers if n < top][-1:]
            texts.append("\n".join(parts))
    return texts


def _js_texts(source: str) -> list[str]:
    lines = source.splitlines()
    texts = []
    for m in JS_CALL.finditer(source):
        lineno = source.count("\n", 0, m.start()) + 1
        texts.append("\n".join([m.group(2)] + _comment_block_above(lines, lineno, "//")))
    return texts


def ids_in(text: str, known: set[str]) -> set[str]:
    """The known IDs a tag text names: single, ``X_11_and_12`` shorthand, and ranges."""
    prefixes = sorted({i.rsplit("-", 1)[0] for i in known}, key=len, reverse=True)
    alt = "|".join(map(re.escape, prefixes))
    head = re.compile(
        rf"(?<![A-Z0-9])({alt})[-_ ]?(\d{{2,3}})(?!\d)"
        rf"(?P<tail>(?:[-_ ]+(?:AND|TO)[-_ ]+(?:(?:{alt})[-_ ]?)?\d{{2,3}}(?!\d))*)"
    )
    step = re.compile(rf"[-_ ]+(AND|TO)[-_ ]+(?:(?:{alt})[-_ ]?)?(\d{{2,3}})(?!\d)")
    hits = set()
    for m in head.finditer(text.upper()):
        prefix, width = m.group(1), len(m.group(2))
        prev = int(m.group(2))
        nums = [prev]
        for op, n in step.findall(m.group("tail") or ""):
            n = int(n)
            nums += list(range(prev, n + 1)) if op == "TO" and n >= prev else [n]
            prev = n
        hits |= {f"{prefix}-{n:0{width}d}" for n in nums}
    return hits & known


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
            elif path.suffix in JS_SUFFIXES:
                texts = _js_texts(path.read_text(encoding="utf-8"))
            else:
                continue
            for text in texts:
                for i in ids_in(text, known):
                    if str(path.relative_to(repo)) not in where.get(i, []):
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
