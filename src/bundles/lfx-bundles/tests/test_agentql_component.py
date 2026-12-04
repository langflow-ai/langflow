"""AgentQL loads in the editor: its integer Wait For range uses an integer step."""

from __future__ import annotations

from lfx_bundles.agentql.agentql_api import AgentQL


def test_should_build_frontend_node():
    node = AgentQL().to_frontend_node()

    range_spec = node["data"]["node"]["template"]["wait_for"]["range_spec"]
    assert range_spec == {"step_type": "int", "min": 0.0, "max": 10.0, "step": 1.0}
