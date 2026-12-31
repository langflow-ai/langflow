from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import lfx.custom.custom_component.component as component_module
import pytest
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.custom.custom_component.component import Component
from lfx.custom.custom_component.custom_component import CustomComponent
from lfx.custom.utils import update_component_build_config
from lfx.graph import Graph
from lfx.inputs.inputs import (
    AuthInput,
    ConnectionInput,
    ConnectionRefInput,
    DataInput,
    DictInput,
    FileInput,
    McpInput,
    MultilineSecretInput,
    SecretStrInput,
    StrInput,
    TableInput,
)
from lfx.schema.data import Data
from lfx.schema.dotdict import dotdict
from lfx.schema.message import Message
from lfx.services.cache.utils import CacheMiss
from lfx.services.tracing.service import TracingService
from lfx.template import Output

crewai_available = False
try:
    import crewai  # noqa: F401

    crewai_available = True
except ImportError:
    pass


def test_set_invalid_output():
    chatinput = ChatInput()
    chatoutput = ChatOutput()
    with pytest.raises(ValueError, match="Method build_config is not a valid output of ChatInput"):
        chatoutput.set(input_value=chatinput.build_config)


@pytest.mark.parametrize("repr_value", ["", "Explicit preview", {"preview": "Explicit preview"}])
def test_custom_repr_tracks_status_without_overwriting_explicit_value(repr_value):
    component = Component()
    component.repr_value = repr_value
    component.status = "First output"
    first_repr = component.custom_repr()

    component.status = "Second output"
    second_repr = component.custom_repr()

    if repr_value == "":
        assert first_repr == "First output"
        assert second_repr == "Second output"
    else:
        assert first_repr == second_repr
        assert "Explicit preview" in second_repr
    assert component.repr_value == repr_value


@pytest.mark.xfail(reason="CrewAI is not outdated")
def test_set_component():
    from lfx.components.crewai import CrewAIAgentComponent, SequentialTaskComponent

    crewai_agent = CrewAIAgentComponent()
    task = SequentialTaskComponent()
    task.set(agent=crewai_agent)
    assert task._edges[0]["source"] == crewai_agent._id
    assert crewai_agent in task._components


def _output_required_inputs_are_in_inputs(output: Output, inputs: list[str]):
    return all(input_type in inputs for input_type in output.required_inputs)


def _assert_all_outputs_have_different_required_inputs(outputs: list[Output]):
    required_inputs = [tuple(output.required_inputs) for output in outputs]
    assert len(required_inputs) == len(set(required_inputs)), "All outputs must have different required inputs"
    return True


# These don't make a ton of sense to test because the inputs are dynamic
# def test_set_required_inputs():
#     chatinput = ChatInput()

#     assert all(_output_required_inputs_are_in_inputs(output, chatinput._inputs) for output in chatinput.outputs)
#     assert _assert_all_outputs_have_different_required_inputs(chatinput.outputs)


# def test_set_required_inputs_various_components():
#     chatinput = ChatInput()
#     chatoutput = ChatOutput()
#     task = SequentialTaskComponent()
#     agent = AgentComponent()
#     openai_component = OpenAIModelComponent()

#     assert all(_output_required_inputs_are_in_inputs(output, chatinput._inputs) for output in chatinput.outputs)
#     assert all(_output_required_inputs_are_in_inputs(output, chatoutput._inputs) for output in chatoutput.outputs)
#     assert all(_output_required_inputs_are_in_inputs(output, task._inputs) for output in task.outputs)
#     assert all(_output_required_inputs_are_in_inputs(output, agent._inputs) for output in agent.outputs)
#     assert all(
#         _output_required_inputs_are_in_inputs(output, openai_component._inputs) for output in openai_component.outputs
#     )

#     assert _assert_all_outputs_have_different_required_inputs(chatinput.outputs)
#     assert _assert_all_outputs_have_different_required_inputs(chatoutput.outputs)
#     assert _assert_all_outputs_have_different_required_inputs(task.outputs)
#     assert _assert_all_outputs_have_different_required_inputs(agent.outputs)


@pytest.mark.asyncio
async def test_update_component_build_config_sync():
    class TestComponent(CustomComponent):
        def update_build_config(
            self,
            build_config: dotdict,
            field_value: Any,  # noqa: ARG002
            field_name: str | None = None,  # noqa: ARG002
        ):
            build_config["foo"] = "bar"
            return build_config

    component = TestComponent()
    build_config = dotdict()
    build_config = await update_component_build_config(component, build_config, "", "")
    assert build_config["foo"] == "bar"


@pytest.mark.asyncio
async def test_update_component_build_config_async():
    class TestComponent(CustomComponent):
        async def update_build_config(
            self,
            build_config: dotdict,
            field_value: Any,  # noqa: ARG002
            field_name: str | None = None,  # noqa: ARG002
        ):
            build_config["foo"] = "bar"
            return build_config

    component = TestComponent()
    build_config = dotdict()
    build_config = await update_component_build_config(component, build_config, "", "")
    assert build_config["foo"] == "bar"


@pytest.mark.asyncio
async def test_send_message_without_database():
    from unittest.mock import AsyncMock

    component = Component()
    event_manager = MagicMock()
    component._event_manager = event_manager
    message = Message(text="Hello", session_id="session", flow_id=None, sender="User", sender_name="Test")

    # Mock _store_message to avoid database interaction
    async def mock_store_message(msg):
        # Simulate what _store_message does: add an ID and return the message
        msg.data["id"] = "test-message-id"
        return msg

    component._store_message = AsyncMock(side_effect=mock_store_message)

    result = await component.send_message(message)
    assert isinstance(result, Message)
    assert result.text == "Hello"
    assert result.sender == "User"
    assert result.sender_name == "Test"
    # Verify the message was stored (mock was called)
    component._store_message.assert_called_once()
    # The focus is on testing the message handling logic, not the database persistence layer
    assert event_manager.on_message.called


@pytest.mark.asyncio
async def test_store_message_merges_runtime_session_metadata(monkeypatch):
    """Runtime provenance overrides component metadata before persistence."""
    component = Component()
    component.set_vertex(
        SimpleNamespace(
            graph=MagicMock(
                flow_id=None,
                run_id=None,
                user_id=None,
                end_user_id=None,
                session_metadata={"source": "api", "runtime_key": "runtime"},
            )
        )
    )
    monkeypatch.setattr("lfx.services.deps.get_tracing_service", lambda: None)
    message = Message(
        text="hello",
        sender="User",
        sender_name="User",
        session_id="session",
        session_metadata={"source": "playground", "component_key": "component"},
    )
    stored = AsyncMock(return_value=[message])
    monkeypatch.setattr(component_module, "astore_message", stored)

    result = await component._store_message(message)

    assert result.session_metadata == {
        "source": "api",
        "component_key": "component",
        "runtime_key": "runtime",
    }
    assert stored.await_args.kwargs == {"flow_id": None, "run_id": None, "user_id": None}


@pytest.mark.asyncio
async def test_store_message_drops_untrusted_source_metadata(monkeypatch):
    """A client-provided source is not persisted without trusted graph metadata."""
    component = Component()
    component.set_vertex(
        SimpleNamespace(
            graph=MagicMock(
                flow_id=None,
                run_id=None,
                user_id=None,
                end_user_id=None,
                session_metadata=None,
            )
        )
    )
    monkeypatch.setattr("lfx.services.deps.get_tracing_service", lambda: None)
    message = Message(
        text="hello",
        sender="User",
        sender_name="User",
        session_id="session",
        session_metadata={"source": "api", "component_key": "component"},
    )
    stored = AsyncMock(return_value=[message])
    monkeypatch.setattr(component_module, "astore_message", stored)

    result = await component._store_message(message)

    assert result.session_metadata == {"component_key": "component"}


@pytest.mark.asyncio
async def test_store_message_clears_untrusted_source_only_metadata(monkeypatch):
    """Sanitization clears metadata when source was its only untrusted key."""
    component = Component()
    component.set_vertex(
        SimpleNamespace(
            graph=MagicMock(
                flow_id=None,
                run_id=None,
                user_id=None,
                end_user_id=None,
                session_metadata=None,
            )
        )
    )
    monkeypatch.setattr("lfx.services.deps.get_tracing_service", lambda: None)
    message = Message(
        text="hello",
        sender="User",
        sender_name="User",
        session_id="session",
        session_metadata={"source": "api"},
    )
    stored = AsyncMock(return_value=[message])
    monkeypatch.setattr(component_module, "astore_message", stored)

    result = await component._store_message(message)

    assert result.session_metadata is None
    assert stored.await_args.args[0].session_metadata is None


@pytest.mark.asyncio
async def test_update_stored_message_preserves_runtime_session_source(monkeypatch):
    """Streaming updates cannot overwrite the server's source classification."""
    component = Component()
    component.set_vertex(
        SimpleNamespace(
            graph=MagicMock(
                flow_id=None,
                session_metadata={"source": "api", "runtime_key": "trusted"},
            )
        )
    )
    message = Message(
        text="hello",
        sender="User",
        sender_name="User",
        session_id="session",
        session_metadata={"source": "playground", "component_key": "component"},
    )
    stored = AsyncMock(side_effect=lambda current: [current])
    monkeypatch.setattr(component_module, "aupdate_messages", stored)

    result = await component._update_stored_message(message)

    assert result.session_metadata == {
        "source": "api",
        "component_key": "component",
        "runtime_key": "trusted",
    }


@pytest.mark.asyncio
async def test_process_chunk_marks_first_event_partial_without_mutating_message():
    component = Component()
    messages: list[dict] = []
    tokens: list[dict] = []

    class EventManager:
        def on_message(self, data):
            messages.append(data)

        def on_token(self, data):
            tokens.append(data)

    component._event_manager = EventManager()
    message = Message(text="", sender="AI")
    message.properties.state = "complete"

    complete_message = await component._process_chunk("", "", "message-id", message, first_chunk=True)

    assert complete_message == ""
    assert message.properties.state == "complete"
    assert messages[0]["properties"]["state"] == "partial"
    assert tokens == [{"chunk": "", "id": "message-id"}]


@pytest.mark.usefixtures("use_noop_session")
@pytest.mark.asyncio
async def test_agent_component_send_message_events(monkeypatch):  # noqa: ARG001
    try:
        import langchain  # noqa: F401
    except ImportError:
        pytest.skip("Langchain is not installed")

    from lfx.components.models_and_agents.agent import AgentComponent

    event_manager = MagicMock()
    agent = AgentComponent(
        agent_llm="OpenAI",
        input_value="Hello",
        system_prompt="You are a helpful assistant.",
        tools=[],
        _session_id="test-session",
    )
    agent._event_manager = event_manager
    message = Message(text="Hello", session_id="test-session", flow_id=None, sender="User", sender_name="Test")

    result = await agent.send_message(message)
    assert isinstance(result, Message)
    assert result.text == "Hello"
    assert result.sender == "User"
    assert result.sender_name == "Test"
    # The focus is on testing the message handling logic, not the database persistence layer
    assert event_manager.on_message.called


def test_extract_data_returns_dataframe_unchanged():
    pd = pytest.importorskip("pandas")

    component = Component()
    dataframe = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})

    extracted = component.extract_data(dataframe)
    assert extracted is dataframe


def test_extract_data_returns_series_unchanged():
    pd = pytest.importorskip("pandas")

    component = Component()
    series = pd.Series([1, 2, 3], name="numbers")

    extracted = component.extract_data(series)
    assert extracted is series


def test_trace_redacts_runtime_and_metadata_secrets():
    class TraceComponent(Component):
        inputs = [
            # These two types do not opt into the predefined-input trace map,
            # so they exercise the runtime-input map exclusively.
            SecretStrInput(name="runtime_secret", display_name="Runtime Secret"),
            StrInput(name="runtime_label", display_name="Runtime Label", value="metadata-safe-label"),
            MultilineSecretInput(
                name="metadata_secret",
                display_name="Metadata Secret",
                value="metadata-secret-sentinel",  # pragma: allowlist secret
            ),
        ]

    component = TraceComponent()
    component.set_attributes(
        {
            "runtime_secret": "secret-sentinel",  # pragma: allowlist secret
            "runtime_label": "runtime-safe-label",
            "metadata_secret": "runtime-metadata-secret-sentinel",  # pragma: allowlist secret
        }
    )

    assert component.get_trace_as_inputs() == {
        "runtime_secret": "**********",
        "runtime_label": "runtime-safe-label",
        "metadata_secret": "**********",
    }
    assert component.get_trace_as_metadata() == {
        "runtime_label": "metadata-safe-label",
        "metadata_secret": "**********",
    }


def test_trace_masks_credential_field_types():
    class TraceComponent(Component):
        inputs = [
            AuthInput(name="auth", value="https://auth.example.com/?code=metadata-sentinel"),
            ConnectionInput(
                name="connection",
                value="postgresql://app:metadata-sentinel@db/app",  # pragma: allowlist secret
            ),
            McpInput(name="mcp_server", value={"name": "server", "config": {"env": {"TOKEN": "metadata-sentinel"}}}),
            # A connection reference is a non-secret handle and a file path is not a credential.
            ConnectionRefInput(name="connection_ref", provider="github", value="github/metadata"),
            FileInput(name="path", value="/data/metadata.txt"),
            StrInput(name="label", value="metadata-label"),
        ]

    component = TraceComponent()
    component.set_attributes(
        {
            "auth": "https://auth.example.com/?code=runtime-sentinel",
            "connection": "postgresql://app:runtime-sentinel@db/app",  # pragma: allowlist secret
            "mcp_server": {"name": "server", "config": {"headers": {"Authorization": "Bearer runtime-sentinel"}}},
            "connection_ref": "github/runtime",
            "path": "/data/runtime.txt",
            "label": "runtime-label",
        }
    )

    masked = {"auth": "**********", "connection": "**********", "mcp_server": "**********"}
    assert component.get_trace_as_inputs() == {
        **masked,
        "connection_ref": "github/runtime",
        "path": "/data/runtime.txt",
        "label": "runtime-label",
    }
    assert component.get_trace_as_metadata() == {
        **masked,
        "connection_ref": "github/metadata",
        "path": "/data/metadata.txt",
        "label": "metadata-label",
    }


def test_trace_masks_credential_headers():
    class TraceComponent(Component):
        inputs = [
            # MCP Tools holds headers as a dict, API Request as key/value rows (Data when connected).
            DictInput(name="headers", is_list=True),
            TableInput(
                name="api_headers",
                value=[
                    {"key": "Proxy-Authorization", "value": "Basic metadata-sentinel"},
                    {"key": "User-Agent", "value": "Langflow/1.0"},
                ],
            ),
            TableInput(name="connected_headers", value=[]),
        ]

    component = TraceComponent()
    component.set_attributes(
        {
            "headers": {
                "Authorization": "Bearer runtime-sentinel",
                "X-Goog-Api-Key": "runtime-sentinel",
                "X-RapidAPI-Key": "runtime-sentinel",
                "X-RapidAPIKey": "runtime-sentinel",  # pragma: allowlist secret
                "auth": "runtime-sentinel",
                "X-Tenant": "acme",
            },
            "api_headers": [
                {"key": "x-api-key", "value": "runtime-sentinel"},
                {"key": "api-key", "value": "runtime-sentinel"},
                {"key": "Private-Token", "value": "runtime-sentinel"},
                {"key": "X-Vault-Token", "value": "runtime-sentinel"},
                {"key": "X-UserToken", "value": "runtime-sentinel"},
                {"key": "X-PassWord", "value": "runtime-sentinel"},
                {"key": "X-Credentials", "value": "runtime-sentinel"},
                {"key": "X-Passwd", "value": "runtime-sentinel"},
                {"key": "DSN", "value": "runtime-sentinel"},
                {"key": "Connection-String", "value": "runtime-sentinel"},
                {"key": "Authorization ", "value": "Bearer runtime-sentinel"},
                {"key": "Cookie", "value": "session=runtime-sentinel"},
                {"key": "Accept", "value": "application/json"},
                {"key": "X-Token-Count", "value": "128"},
            ],
            "connected_headers": Data(data={"X-Auth-Token": "runtime-sentinel", "X-Tenant": "acme"}),
        }
    )

    assert component.get_trace_as_inputs() == {
        "headers": {
            "Authorization": "**********",
            "X-Goog-Api-Key": "**********",
            "X-RapidAPI-Key": "**********",
            "X-RapidAPIKey": "**********",
            "auth": "**********",
            "X-Tenant": "acme",
        },
        "api_headers": [
            {"key": "x-api-key", "value": "**********"},
            {"key": "api-key", "value": "**********"},
            {"key": "Private-Token", "value": "**********"},
            {"key": "X-Vault-Token", "value": "**********"},
            {"key": "X-UserToken", "value": "**********"},
            {"key": "X-PassWord", "value": "**********"},
            {"key": "X-Credentials", "value": "**********"},
            {"key": "X-Passwd", "value": "**********"},
            {"key": "DSN", "value": "**********"},
            {"key": "Connection-String", "value": "**********"},
            {"key": "Authorization ", "value": "**********"},
            {"key": "Cookie", "value": "**********"},
            {"key": "Accept", "value": "application/json"},
            {"key": "X-Token-Count", "value": "128"},
        ],
        "connected_headers": [Data(data={"X-Auth-Token": "**********", "X-Tenant": "acme"})],
    }
    assert component.get_trace_as_metadata() == {
        "api_headers": [
            {"key": "Proxy-Authorization", "value": "**********"},
            {"key": "User-Agent", "value": "Langflow/1.0"},
        ],
        "connected_headers": [],
    }


def test_trace_masks_credential_header_values_repeated_in_other_inputs():
    class TraceComponent(Component):
        inputs = [DictInput(name="headers", is_list=True), StrInput(name="curl")]

    component = TraceComponent()
    component.set_attributes(
        {
            "headers": {"Authorization": "Bearer runtime-sentinel", "X-Tenant": "acme"},
            "curl": "curl -H 'Authorization: Bearer runtime-sentinel' -H 'X-Tenant: acme' https://example.com",
        }
    )

    assert component.get_trace_as_inputs() == {
        "headers": {"Authorization": "**********", "X-Tenant": "acme"},
        "curl": "curl -H 'Authorization: **********' -H 'X-Tenant: acme' https://example.com",
    }


def test_trace_masks_headers_in_configured_log_redact_keys(monkeypatch):
    monkeypatch.setenv("LANGFLOW_LOG_REDACT_KEYS", "x-company-credential, X-Company-Signature")

    class TraceComponent(Component):
        inputs = [TableInput(name="api_headers", value=[])]

    component = TraceComponent()
    component.set_attributes(
        {
            "api_headers": [
                {"key": "X-Company-Credential", "value": "runtime-sentinel"},
                {"key": "X-Company-Signature", "value": "runtime-sentinel"},
                {"key": "X-Company-Region", "value": "eu"},
            ]
        }
    )

    assert component.get_trace_as_inputs()["api_headers"] == [
        {"key": "X-Company-Credential", "value": "**********"},
        {"key": "X-Company-Signature", "value": "**********"},
        {"key": "X-Company-Region", "value": "eu"},
    ]


def test_trace_masks_credential_headers_nested_under_other_keys():
    class TraceComponent(Component):
        inputs = [DictInput(name="headers", is_list=True), TableInput(name="api_headers", value=[])]

    nested = {"headers": {"Authorization": "Bearer runtime-sentinel", "X-Tenant": "acme"}}
    component = TraceComponent()
    component.set_attributes({"headers": nested, "api_headers": [Data(data=nested)]})

    masked = {"headers": {"Authorization": "**********", "X-Tenant": "acme"}}
    assert component.get_trace_as_inputs() == {"headers": masked, "api_headers": [Data(data=masked)]}
    # Trace outputs and logs hide the nested value too.
    assert component._sanitize_trace_value("sent Bearer runtime-sentinel") == "sent **********"


class _RecordingTracingService(TracingService):
    """The minimal tracing service, keeping the outputs and logs a component sends to it."""

    def __init__(self):
        super().__init__()
        self.outputs: list[dict] = []
        self.logs: list[Any] = []

    def set_outputs(self, trace_name, outputs, output_metadata=None):  # noqa: ARG002
        self.outputs.append(outputs)

    def add_log(self, trace_name, log):  # noqa: ARG002
        self.logs.append(log)


class _CredentialEchoComponent(Component):
    inputs = [
        AuthInput(name="auth"),
        ConnectionInput(name="connection"),
        McpInput(name="mcp_server"),
        TableInput(name="api_headers", value=[]),
    ]
    outputs = [Output(name="echo", display_name="Echo", method="build_echo")]

    def build_echo(self) -> Data:
        headers = {row["key"]: row["value"] for row in self.api_headers}
        self.log(f"auth={self.auth} authorization={headers['Authorization']}")
        return Data(
            data={"auth": self.auth, "connection": self.connection, "mcp_server": self.mcp_server, "headers": headers}
        )


class _ReceiverComponent(Component):
    inputs = [DataInput(name="data")]
    outputs = [Output(name="received", display_name="Received", method="build_received")]

    def build_received(self) -> Data:
        return self.data


_MCP_SERVER = {
    "name": "github",
    "config": {
        "command": "uvx",
        "args": ["mcp-server-github"],
        "url": "https://mcp.example.com/sse",
        "env": {"GITHUB_TOKEN": "env-sentinel", "PORT": "8080"},
        "headers": {"Authorization": "Bearer mcp-sentinel"},
    },
}
# In-tree, AUTH and CONNECTION inputs hold status words and toolkit names, not credentials.
_ECHO = {
    "auth": "validated",
    "connection": "GMAIL",
    "mcp_server": _MCP_SERVER,
    "headers": {"Authorization": "Bearer header-sentinel", "X-Tenant": "acme"},
}


def _credential_echo_graph():
    tracer = _RecordingTracingService()
    producer = _CredentialEchoComponent(_id="producer", _tracing_service=tracer)
    producer.set(
        auth=_ECHO["auth"],
        connection=_ECHO["connection"],
        mcp_server=_MCP_SERVER,
        api_headers=[{"key": name, "value": value} for name, value in _ECHO["headers"].items()],
    )
    receiver = _ReceiverComponent(_id="receiver")
    receiver.set(data=producer.build_echo)
    return tracer, producer, receiver, Graph(producer, receiver)


@pytest.mark.asyncio
async def test_trace_outputs_and_logs_mask_credential_input_values():
    tracer, producer, receiver, graph = _credential_echo_graph()

    async for _ in graph.async_start():
        pass

    # AUTH and CONNECTION values, the server name, command, args, url and ordinary env entries stay
    # visible, as do ordinary headers.
    masked = {
        "auth": "validated",
        "connection": "GMAIL",
        "mcp_server": {
            "name": "github",
            "config": {
                **_MCP_SERVER["config"],
                "env": {"GITHUB_TOKEN": "**********", "PORT": "8080"},
                "headers": {"Authorization": "**********"},
            },
        },
        "headers": {"Authorization": "**********", "X-Tenant": "acme"},
    }
    assert tracer.outputs
    for outputs in tracer.outputs:
        assert outputs == {"echo": Data(data=masked)}
    assert [log.message for log in tracer.logs] == ["auth=validated authorization=**********"]

    # Only the copies sent to the tracer change: the edge value, what the receiver got and the
    # component's own logs keep the real values.
    assert producer.get_output("echo").value.data == _ECHO
    assert receiver.get_output("received").value.data == _ECHO
    assert [log.message for log in producer.get_output_logs()["echo"]] == [
        "auth=validated authorization=Bearer header-sentinel"
    ]


@pytest.mark.asyncio
async def test_trace_output_masking_leaves_frozen_downstream_values_unchanged():
    store = {}

    async def get_cache(key):
        return store.get(key, CacheMiss())

    async def set_cache(key, data):
        store[key] = {"result": data}
        return True

    # The second run reads the frozen producer's cached result, which is what the receiver gets.
    received = []
    for frozen in (False, True):
        _, _, receiver, graph = _credential_echo_graph()
        graph.get_vertex("producer").frozen = frozen
        for vertex_id in ("producer", "receiver"):
            await graph.build_vertex(vertex_id, get_cache=get_cache, set_cache=set_cache)
        received.append(receiver.get_output("received").value.data)

    assert received == [_ECHO, _ECHO]
