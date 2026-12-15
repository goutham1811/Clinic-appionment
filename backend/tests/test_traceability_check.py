"""The plan-to-test traceability check (issue #56, slice B2)."""

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_traceability.py"
spec = importlib.util.spec_from_file_location("check_traceability", SCRIPT)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

PLAN = """\
### A.2 Setup

| FOO-01 | P0 | ignored: outside A.3 to A.7 | x | 1 |

### A.3 Seam 1

#### A.3.1 Things (FOO)

| ID | Pri | Scenario | Expected | Ref |
|---|---|---|---|---|
| FOO-01 | P0 | a | b | 1 |
| FOO-02 | P0 | a | b | 1 |
| FOO-03 | P1 | a | b | 1 |
| E2E-01 | P0 | a | b | 1 |

### A.8 Traceability

| FOO-09 | P0 | ignored: after A.7 | x | 1 |
"""


def _repo(tmp_path, test_source, plan=PLAN):
    (tmp_path / "docs").mkdir(parents=True)
    (tmp_path / "docs" / "plan.md").write_text(plan)
    tests = tmp_path / "backend" / "tests"
    tests.mkdir(parents=True)
    (tests / "test_x.py").write_text(test_source)
    return tmp_path


def test_parses_only_sections_a3_to_a7(tmp_path):
    reqs = tool.parse_requirements(PLAN)
    assert reqs == {"FOO-01": "P0", "FOO-02": "P0", "FOO-03": "P1", "E2E-01": "P0"}


def test_fails_when_a_p0_id_has_no_test(tmp_path, capsys):
    repo = _repo(tmp_path, 'def test_foo_01_works():\n    pass\n\n"""FOO-03 only."""\n')
    assert tool.main(["--repo", str(repo)]) == 1
    out = capsys.readouterr().out
    assert "FOO-02" in out and "E2E-01" in out and "FOO-01" not in out.split("no test")[1]


def test_passes_when_every_p0_id_is_named_by_a_name_or_docstring(tmp_path):
    source = (
        "def test_foo_01_works():\n    pass\n\n"
        'def test_second():\n    """FOO-02: the second one."""\n\n'
        "class TestE2E:\n    def test_e2e_01(self):\n        pass\n"
    )
    assert tool.main(["--repo", str(_repo(tmp_path, source))]) == 0


def test_a_plain_comment_or_string_does_not_count(tmp_path):
    source = '# FOO-01 FOO-02 E2E-01\nX = "FOO-01 FOO-02 E2E-01"\n'
    assert tool.main(["--repo", str(_repo(tmp_path, source))]) == 1


def _covered(tmp_path, source, ids=("FOO-01", "FOO-02", "FOO-03", "FOO-04")):
    return set(tool.covered_ids(_repo(tmp_path, source), set(ids)))


def test_an_id_prefix_of_a_longer_id_does_not_match(tmp_path):
    source = "def test_foo_010():\n    pass\n\ndef test_foo_02():\n    pass\n"
    assert _covered(tmp_path, source, ("FOO-01",)) == set()


def test_ids_written_without_a_separator_match(tmp_path):
    assert _covered(tmp_path, "def test_foo02_works():\n    pass\n") == {"FOO-02"}


def test_shared_prefix_shorthand_covers_both_ids(tmp_path):
    assert _covered(tmp_path, "def test_foo_01_and_03_together():\n    pass\n") == {
        "FOO-01",
        "FOO-03",
    }


def test_ranges_expand_in_names_and_docstrings(tmp_path):
    named = "def test_foo_01_to_03():\n    pass\n"
    assert _covered(tmp_path, named) == {"FOO-01", "FOO-02", "FOO-03"}
    doc = 'def test_it():\n    """FOO-02 to FOO-04 hold."""\n'
    assert _covered(tmp_path / "b", doc) == {"FOO-02", "FOO-03", "FOO-04"}


def test_module_and_class_docstrings_and_disclaimers_do_not_count(tmp_path):
    source = (
        '"""Covers FOO-01. This file does not test FOO-02."""\n\n'
        'class TestThing:\n    """FOO-03."""\n\n'
        "    def test_unrelated(self):\n        pass\n"
    )
    assert _covered(tmp_path, source) == set()


def test_a_test_function_docstring_or_comment_above_counts(tmp_path):
    source = (
        '# FOO-01\n@decorator\ndef test_a():\n    pass\n\ndef test_b():\n    """FOO-02: thing."""\n'
    )
    assert _covered(tmp_path, source) == {"FOO-01", "FOO-02"}


def test_a_section_divider_tags_the_tests_below_it(tmp_path):
    source = "# ---- FOO-03 -- the section\n\ndef test_a():\n    pass\n"
    assert _covered(tmp_path, source) == {"FOO-03"}


def test_a_comment_inside_a_function_or_helper_does_not_count(tmp_path):
    source = "def helper():\n    # FOO-01\n    pass\n\ndef test_a():\n    # FOO-02\n    pass\n"
    assert _covered(tmp_path, source) == set()


def _js(tmp_path, name, source):
    repo = _repo(tmp_path, "")
    (repo / "frontend" / "e2e").mkdir(parents=True)
    (repo / "frontend" / "e2e" / name).write_text(source)
    return repo


def test_js_test_titles_and_comments_count_for_every_spec_suffix(tmp_path):
    for n, suffix in enumerate((".ts", ".tsx", ".jsx", ".mjs", ".js")):
        repo = _js(tmp_path / str(n), "a" + suffix, "test('FOO-01 does a thing', () => {});\n")
        assert set(tool.covered_ids(repo, {"FOO-01"})) == {"FOO-01"}, suffix
    commented = "// FOO-02\ntest('does a thing', async () => {});\n"
    repo = _js(tmp_path / "c", "b.ts", commented)
    assert set(tool.covered_ids(repo, {"FOO-02"})) == {"FOO-02"}


def test_a_js_string_that_is_not_a_test_title_does_not_count(tmp_path):
    repo = _js(tmp_path, "a.ts", "const x = 'FOO-01';\n")
    assert tool.covered_ids(repo, {"FOO-01"}) == {}


def test_all_lists_p1_gaps_but_does_not_fail_on_them(tmp_path, capsys):
    repo = _repo(tmp_path, "def test_foo_01():\n    pass\ndef test_foo_02():\n    pass\n")
    _known(repo, "E2E-01\n")
    assert tool.main(["--repo", str(repo), "--all"]) == 0
    out = capsys.readouterr().out
    assert "P1" in out and "FOO-03" in out


def test_exit_code_2_when_the_plan_has_no_ids(tmp_path, capsys):
    repo = _repo(tmp_path, "def test_foo_01():\n    pass\n", plan="# nothing here\n")
    assert tool.main(["--repo", str(repo)]) == 2


def _known(repo, text):
    (repo / "backend" / "scripts").mkdir(parents=True)
    (repo / "backend" / "scripts" / "traceability_known_gaps.txt").write_text(text)


def test_listed_known_gaps_do_not_fail(tmp_path):
    repo = _repo(tmp_path, "def test_foo_01():\n    pass\n")
    _known(repo, "# older gaps\nFOO-02  # no test yet\nE2E-01\n")
    assert tool.main(["--repo", str(repo)]) == 0


def test_a_known_gap_that_now_has_a_test_fails_until_removed(tmp_path):
    repo = _repo(tmp_path, "def test_foo_01():\n    pass\ndef test_foo_02():\n    pass\n")
    _known(repo, "FOO-02\nE2E-01\n")
    assert tool.main(["--repo", str(repo)]) == 1


def test_a_stale_non_p0_known_gap_entry_fails(tmp_path, capsys):
    repo = _repo(tmp_path, "def test_foo_01():\n    pass\n")
    _known(repo, "FOO-02\nE2E-01\nFOO-03\n")
    assert tool.main(["--repo", str(repo)]) == 1
    assert "FOO-03" in capsys.readouterr().out
