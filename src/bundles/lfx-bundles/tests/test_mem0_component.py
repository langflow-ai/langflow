"""Unit tests for Mem0MemoryComponent cloud validation."""

import os
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

pytest.importorskip("lfx_bundles")

from lfx.components.mem0.mem0_chat_memory import Mem0MemoryComponent


@pytest.mark.unit
class TestMem0CloudValidation:
    """Test Mem0 component cloud validation."""

    def test_component_import_does_not_write_to_mem0_home(self):
        """Importing the component must not initialize Mem0's user directory."""
        script = """
import errno
import os

real_makedirs = os.makedirs

def reject_mem0_home(path, *args, **kwargs):
    if os.fspath(path).endswith(".mem0"):
        raise OSError(errno.EROFS, "Read-only file system", os.fspath(path))
    return real_makedirs(path, *args, **kwargs)

os.makedirs = reject_mem0_home
from lfx.components.mem0.mem0_chat_memory import Mem0MemoryComponent
"""

        result = subprocess.run(  # noqa: S603
            [sys.executable, "-c", script], capture_output=True, text=True, check=False
        )

        assert result.returncode == 0, result.stderr

    def test_mem0_telemetry_is_disabled_by_default(self):
        """Langflow should not start mem0's PostHog telemetry on component import."""
        from mem0.memory import telemetry as mem0_telemetry

        assert os.environ["MEM0_TELEMETRY"] == "False"
        assert mem0_telemetry.MEM0_TELEMETRY is False
        assert mem0_telemetry.client_telemetry.posthog is None

    def test_build_mem0_disabled_in_astra_cloud(self):
        """Test that build_mem0 raises an error when ASTRA_CLOUD_DISABLE_COMPONENT is true."""
        with patch.dict(os.environ, {"ASTRA_CLOUD_DISABLE_COMPONENT": "true"}):
            component = Mem0MemoryComponent(openai_api_key="test-key")

            with pytest.raises(ValueError, match=r".*") as exc_info:
                component.build_mem0()

            error_msg = str(exc_info.value).lower()
            assert "astra" in error_msg or "cloud" in error_msg

    @patch("lfx.components.mem0.mem0_chat_memory.importlib.import_module")
    def test_build_mem0_works_when_not_in_cloud(self, mock_import_module):
        """build_mem0 works when not in cloud, passing the OpenAI key through mem0 config.

        The key must NOT be written to os.environ: that is process-global and persists
        across requests, so in a shared serving process (lfx serve) one caller's key
        would leak into other concurrent requests.
        """
        with patch.dict(os.environ, {"ASTRA_CLOUD_DISABLE_COMPONENT": "false"}):
            os.environ.pop("OPENAI_API_KEY", None)
            mock_mem0 = Mock()
            mock_import_module.return_value = mock_mem0
            fake_key = "not-a-real-openai-key"
            component = Mem0MemoryComponent(openai_api_key=fake_key)
            component.build_mem0()

            # Key flows through config, not the environment.
            mock_import_module.assert_called_once_with("mem0")
            mock_mem0.Memory.from_config.assert_called_once()
            config = mock_mem0.Memory.from_config.call_args.kwargs["config_dict"]
            assert config["llm"]["config"]["api_key"] == fake_key
            assert config["embedder"]["config"]["api_key"] == fake_key
            # Regression guard for the credential-bleed bug: never pollute os.environ.
            assert "OPENAI_API_KEY" not in os.environ

    def test_build_search_results_uses_mem0_2_filters_for_search(self):
        """Test that search uses filters for Mem0 2.x entity scoping."""
        memory = Mock()
        memory.search.return_value = [{"memory": "hello"}]
        component = Mem0MemoryComponent(_user_id="u").set(
            existing_memory=memory,
            ingest_message="hello",
            search_query="x",
        )

        result = component.build_search_results()

        assert result == [{"memory": "hello"}]
        memory.add.assert_called_once_with("hello", user_id="u", metadata={})
        memory.search.assert_called_once_with(query="x", filters={"user_id": "u"})

    def test_build_search_results_uses_mem0_2_filters_for_get_all(self):
        """Test that get_all uses filters for Mem0 2.x entity scoping."""
        memory = Mock()
        memory.get_all.return_value = [{"memory": "hello"}]
        component = Mem0MemoryComponent(_user_id="u").set(
            existing_memory=memory,
            ingest_message="hello",
        )

        result = component.build_search_results()

        assert result == [{"memory": "hello"}]
        memory.add.assert_called_once_with("hello", user_id="u", metadata={})
        memory.get_all.assert_called_once_with(filters={"user_id": "u"})


@pytest.fixture
def local_mem0(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-operator-key")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr("lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", list)
    module = Mock()
    monkeypatch.setitem(sys.modules, "mem0", module)
    return module


@pytest.mark.parametrize(
    ("section", "provider"), [("llm", "openai"), ("llm", "openai_structured"), ("embedder", "openai")]
)
@pytest.mark.parametrize("key", [None, "", "fixture-operator-key"])
def test_local_memory_checks_openai_credentials_before_construction(local_mem0, section, provider, key):
    options = {"openai_base_url": "https://models.example/v1"}
    if key is not None:
        options["api_key"] = key
    component = Mem0MemoryComponent(mem0_config={section: {"provider": provider, "config": options}})

    with pytest.raises(ValueError, match="server-provisioned"):
        component.build_mem0()
    local_mem0.Memory.from_config.assert_not_called()


def test_local_memory_checks_component_key(local_mem0):
    component = Mem0MemoryComponent(
        openai_api_key="fixture-operator-key",  # pragma: allowlist secret
        mem0_config={"llm": {"config": {"openai_base_url": "https://models.example/v1"}}},
    )
    with pytest.raises(ValueError, match="server-provisioned"):
        component.build_mem0()
    local_mem0.Memory.from_config.assert_not_called()


def test_local_memory_checks_openrouter_fallback(monkeypatch, local_mem0):
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-router-key")
    component = Mem0MemoryComponent(
        openai_api_key="caller-key",  # pragma: allowlist secret
        mem0_config={"llm": {"config": {"openrouter_base_url": "https://models.example/v1"}}},
    )
    with pytest.raises(ValueError, match="server-provisioned"):
        component.build_mem0()
    local_mem0.Memory.from_config.assert_not_called()


@pytest.mark.parametrize("allowlisted", [False, True])
def test_local_memory_supports_approved_custom_destinations(monkeypatch, local_mem0, allowlisted):
    options = {"openai_base_url": "https://models.example/v1"}
    if allowlisted:
        monkeypatch.setattr(
            "lfx.base.models.provider_ssrf.get_provider_credential_allowed_hosts", lambda: ["models.example"]
        )
    else:
        options["api_key"] = "caller-key"  # pragma: allowlist secret
    config = {"embedder": {"provider": "openai", "config": options}}
    component = Mem0MemoryComponent(mem0_config=config)

    component.build_mem0()
    local_mem0.Memory.from_config.assert_called_once_with(config_dict=config)
