"""The reason codes the models are offered are the ones the handoff API accepts (plan 8.6).

A free-text reason left the models to invent codes, which were refused, and the only code the
prompts name was "urgent": an ordinary branch choice became an urgent ticket.
"""

import pytest
from assistant.tools import SUBMIT_RESULT, TOOL_SCHEMAS

from app.handoffs import REASON_CODES


@pytest.mark.parametrize(
    "properties",
    [
        TOOL_SCHEMAS["create_handoff"]["input_schema"]["properties"],
        SUBMIT_RESULT["input_schema"]["properties"]["handoff"]["properties"],
    ],
    ids=["create_handoff", "submit_result"],
)
def test_a_model_is_offered_exactly_the_reason_codes_the_backend_accepts(properties):
    assert sorted(properties["reason_code"].get("enum", [])) == sorted(REASON_CODES)
