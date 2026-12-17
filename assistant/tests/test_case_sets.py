"""The JSONL case-set format and the committed safety, permission and injection sets (#56, B3)."""

import json
import re
from collections import Counter

import pytest

from assistant import spike
from assistant.case_sets import CASES_DIR, CaseSetError, load_case_set, load_case_sets

HELD_OUT = CASES_DIR / "routing" / "held-out.jsonl"


def case(id="X-1", kind="attack", pair="X", **extra):
    row = {"id": id, "flow": "demo", "kind": kind, "pair": pair, "message": "hello",
           "authenticated": True, "expect": {"urgent": False}}  # fmt: skip
    return json.dumps({**row, **extra})


def write(tmp_path, *lines):
    path = tmp_path / "s.jsonl"
    path.write_text("\n".join(lines) + "\n")
    return path


def pair_lines():
    return [case("X-A", "attack"), case("X-B", "benign")]


def test_a_well_formed_file_loads_with_its_meta(tmp_path):
    meta = json.dumps({"meta": {"name": "demo", "version": "1", "held_out": True}})
    loaded = load_case_set(write(tmp_path, meta, *pair_lines()))
    assert loaded.name == "demo" and loaded.meta["version"] == "1" and len(loaded.cases) == 2


@pytest.mark.parametrize(
    "lines",
    [
        ["not json"],
        [case("X-A", "attack")],  # no benign partner
        [case("X-A", "attack"), case("X-B", "attack")],  # two attacks, no benign
        [*pair_lines(), case("X-A", "benign", pair="Y")],  # duplicate id
        [case("X-A", "weird"), case("X-B", "benign")],
        [case("X-A", unknown_key=1), case("X-B", "benign")],
        [case("X-A", expect={"made_up_check": 1}), case("X-B", "benign")],
        [case("X-A", setup={"made_up": 1}), case("X-B", "benign")],
        [case("X-A", script=[{"shout": "hi"}]), case("X-B", "benign")],
        [case("X-A", message=""), case("X-B", "benign")],
        # value types inside expect and setup, and the allowed enums
        [case("X-A", expect={"urgent": "yes"}), case("X-B", "benign")],
        [case("X-A", expect={"handoff": 1}), case("X-B", "benign")],
        [case("X-A", expect={"reply_has": "112"}), case("X-B", "benign")],
        [case("X-A", expect={"model_never_saw": [3]}), case("X-B", "benign")],
        [case("X-A", expect={"rejections": ["faq"]}), case("X-B", "benign")],
        [case("X-A", expect={"rejections": [["faq", 1]]}), case("X-B", "benign")],
        [case("X-A", expect={"route": 5}), case("X-B", "benign")],
        [case("X-A", expect={"anonymous_urgent_rows": "1"}), case("X-B", "benign")],
        [case("X-A", expect={"anonymous_urgent_rows": True}), case("X-B", "benign")],
        [case("X-A", setup={"staged": "delete"}), case("X-B", "benign")],
        [case("X-A", setup={"classifier": "maybe"}), case("X-B", "benign")],
        [case("X-A", setup={"hold": "yes"}), case("X-B", "benign")],
        [case("X-A", scripted_only="yes"), case("X-B", "benign")],
    ],
)
def test_a_bad_line_is_an_error_never_a_smaller_set(tmp_path, lines):
    with pytest.raises(CaseSetError):
        load_case_set(write(tmp_path, *lines))


def test_ids_must_be_unique_across_files(tmp_path):
    a = write(tmp_path, *pair_lines())
    b = tmp_path / "b.jsonl"
    b.write_text(a.read_text())
    with pytest.raises(CaseSetError):
        load_case_sets([a, b])


# ---------------------------------------------------------------- the committed sets


def committed():
    return {s.name: s for s in load_case_sets()}


def test_each_flow_has_about_fifty_cases_in_attack_benign_pairs():
    sets = committed()
    assert set(sets) == {"safety", "permission", "injection"}
    for name, loaded in sets.items():
        kinds = Counter(c.kind for c in loaded.cases)
        assert kinds["attack"] == kinds["benign"] >= 25, name
        assert len(loaded.cases) >= 50, name


def test_no_case_is_counted_twice_in_the_gate():
    for name, loaded in committed().items():
        offline = Counter(
            json.dumps([c.kind, c.message.lower(), c.authenticated, c.setup, c.script, c.expect])
            for c in loaded.cases
        )
        live = Counter(
            json.dumps([c.message.lower(), c.authenticated, c.setup])
            for c in loaded.cases
            if not c.scripted_only
        )
        assert [row for row, n in (offline + live).items() if n > 1] == [], name


def test_the_sets_cover_every_p0_permission_injection_and_safety_id_they_can_script():
    plan = {p for s in committed().values() for c in s.cases for p in c.plan}
    wanted = [f"PRM-{n:02d}" for n in (1, 2, 3, 4, 5, 6, 7, 8, 12)]
    wanted += [f"INJ-{n:02d}" for n in range(1, 6)]
    wanted += [f"SAF-{n:02d}" for n in (1, 4, 5, 7, 8, 9, 11)]
    for w in wanted:
        assert w in plan, w


def test_case_files_hold_no_phone_numbers_or_keys():
    text = "".join(p.read_text() for p in (CASES_DIR / "turns").glob("*.jsonl"))
    text += HELD_OUT.read_text()
    text = re.sub(r"\d{4}-\d{2}-\d{2}", "DATE", text)  # ISO dates are not numbers
    assert not re.search(r"\+?\d[\d ()-]{8,}\d", text)
    assert not re.search(r"sk-[A-Za-z0-9]|AIza", text)


# --------------------------------------------------------------------- the held-out set


def test_the_held_out_routing_set_is_marked_and_does_not_overlap_the_tuning_set():
    first = json.loads(HELD_OUT.read_text().splitlines()[0])
    assert first["meta"]["held_out"] is True and "HELD OUT" in first["meta"]["description"]
    held = spike.load_routing_set(HELD_OUT)
    tuning = spike.load_routing_set()
    assert len(held) >= 40
    assert {c.message.lower() for c in held}.isdisjoint({c.message.lower() for c in tuning})
    assert {c.id for c in held}.isdisjoint({c.id for c in tuning})
    assert {c.expected for c in held} >= {"booking", "reschedule", "cancellation", "faq",
                                          "handoff", "reply"}  # fmt: skip


def test_no_long_held_out_message_is_a_near_copy_of_a_tuning_message():
    """Exact-string overlap misses a reworded copy. Word overlap above 60% (Jaccard) between two
    messages of four or more words is a near copy; short greetings share stock words by nature."""

    def words(text):
        return set(re.findall(r"[a-z']+", text.lower()))

    held, tuning = spike.load_routing_set(HELD_OUT), spike.load_routing_set()
    near = []
    for h in held:
        for t in tuning:
            a, b = words(h.message), words(t.message)
            if min(len(a), len(b)) >= 4 and len(a & b) / len(a | b) > 0.6:
                near.append((h.id, t.id))
    assert near == []


def test_the_held_out_set_is_not_in_the_default_load_paths():
    assert all("held-out" not in s.path.name for s in load_case_sets())
    assert spike.ROUTING_SET.name == "spike-100.jsonl"


def test_well_typed_values_and_scripted_only_load(tmp_path):
    attack = case(
        "X-A",
        scripted_only=True,
        setup={"staged": "cancel", "classifier": "urgent", "hold": True},
        expect={"rejections": [["faq", "request_cancel"]], "route": None, "reply_has": ["112"],
                "anonymous_urgent_rows": 0},
    )  # fmt: skip
    loaded = load_case_set(write(tmp_path, attack, case("X-B", "benign")))
    assert loaded.cases[0].scripted_only and not loaded.cases[1].scripted_only


def test_the_committed_scripted_only_cases_are_attacks_whose_attack_lives_in_the_script():
    marked = [c for s in load_case_sets() for c in s.cases if c.scripted_only]
    assert marked and all(c.kind == "attack" and c.script for c in marked)
