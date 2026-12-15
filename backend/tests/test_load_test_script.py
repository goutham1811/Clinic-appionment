"""A small load test run exits 0: ``--users`` is free, only p95, errors and correctness gate."""

import json

import load_test


def test_small_users_run_passes(tmp_path):
    out = tmp_path / "load.json"
    code = load_test.main(
        ["--users", "5", "--contention-rounds", "1", "--reads", "1", "--json", str(out)]
    )
    figures = json.loads(out.read_text())
    assert figures["failures"] == []
    assert code == 0
