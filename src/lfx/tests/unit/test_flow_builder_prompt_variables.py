"""The assistant's tools create the inputs for a Prompt Template's {variables}, as the editor does (LE-3786)."""

from lfx.mcp.flow_builder_tools import (
    AddComponent,
    BuildFlowFromSpec,
    ConfigureComponent,
    ConnectComponents,
    _ensure_working_flow,
    drain_flow_events,
    reset_working_flow,
)

TRANSLATE = "Translate this to Spanish and return only the translation: {text}"


def _add(component_type: str) -> str:
    comp = AddComponent()
    comp.set(component_type=component_type)
    return comp.add_component().data["id"]


def _configure(component_id: str, params: str) -> dict:
    comp = ConfigureComponent()
    comp.set(component_id=component_id, params=params)
    return comp.configure_component().data


def _node(component_id: str) -> dict:
    flow = _ensure_working_flow()
    return next(n for n in flow["data"]["nodes"] if n["data"]["id"] == component_id)["data"]["node"]


def test_should_connect_chat_input_to_prompt_variable_when_template_is_configured():
    reset_working_flow()
    chat_input = _add("ChatInput")
    prompt = _add("Prompt Template")

    configured = _configure(prompt, f'{{"template": "{TRANSLATE}"}}')
    assert "error" not in configured, configured

    connect = ConnectComponents()
    connect.set(source_id=chat_input, source_output="message", target_id=prompt, target_input="text")
    connected = connect.connect_components().data
    assert "error" not in connected, connected

    node = _node(prompt)
    assert "Message" in node["template"]["text"]["input_types"]
    assert node["custom_fields"] == {"template": ["text"]}


def test_should_send_the_new_prompt_inputs_to_the_canvas_when_template_is_configured():
    reset_working_flow()
    prompt = _add("Prompt Template")
    drain_flow_events()

    _configure(prompt, f'{{"template": "{TRANSLATE}"}}')

    [event] = drain_flow_events()
    assert event["action"] == "configure"
    assert event["template"]["text"]["input_types"] == _node(prompt)["template"]["text"]["input_types"]
    assert event["custom_fields"] == {"template": ["text"]}


def test_should_keep_values_and_drop_removed_variables_when_template_changes():
    reset_working_flow()
    prompt = _add("Prompt Template")
    _configure(prompt, '{"template": "{text} {tone}"}')
    _configure(prompt, '{"text": "hola"}')

    _configure(prompt, '{"template": "{text} in {language}"}')

    template = _node(prompt)["template"]
    assert template["text"]["value"] == "hola"
    assert "language" in template
    assert "tone" not in template
    assert _node(prompt)["custom_fields"] == {"template": ["text", "language"]}


def test_should_create_double_bracket_variables_when_double_brackets_are_on():
    reset_working_flow()
    prompt = _add("Prompt Template")

    configured = _configure(prompt, '{"use_double_brackets": true, "template": "Answer {{question}}"}')

    assert "error" not in configured, configured
    assert "question" in _node(prompt)["template"]


def test_should_reject_a_reserved_variable_name_and_leave_the_prompt_unchanged():
    reset_working_flow()
    prompt = _add("Prompt Template")
    before = _node(prompt)["template"]["template"]["value"]

    configured = _configure(prompt, '{"template": "Run {code}"}')

    assert "error" in configured
    assert _node(prompt)["template"]["template"]["value"] == before
    assert "code" not in _node(prompt).get("custom_fields", {}).get("template", [])


def test_should_build_a_spec_that_wires_a_prompt_variable():
    reset_working_flow()
    spec = (
        "name: Translate\n"
        "nodes:\n  A: ChatInput\n  P: Prompt Template\n  B: ChatOutput\n"
        "edges:\n  A.message -> P.text\n  P.prompt -> B.input_value\n"
        f"config:\n  P.template: {TRANSLATE}\n"
    )
    build = BuildFlowFromSpec()
    build.set(spec=spec)

    result = build.build_flow().data

    assert "built successfully" in result.get("text", ""), result
    assert any(e["data"]["targetHandle"]["fieldName"] == "text" for e in result["flow"]["data"]["edges"])
