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
    (tmp_path / "docs").mkdir()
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


def test_a_comment_or_plain_string_does_not_count(tmp_path):
    source = '# FOO-01 FOO-02 E2E-01\nX = "FOO-01 FOO-02 E2E-01"\n'
    assert tool.main(["--repo", str(_repo(tmp_path, source))]) == 1


def test_an_id_prefix_of_a_longer_id_does_not_match(tmp_path):
    source = "def test_foo_010():\n    pass\n\ndef test_foo_02():\n    pass\n"
    reqs = {"FOO-01": "P0"}
    assert tool.covered_ids(_repo(tmp_path, source), set(reqs)) == {}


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
