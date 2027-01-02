import gzip
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest
from langchain_core.callbacks import BaseCallbackHandler
from lfx.components.langchain_utilities.csv_agent import CSVAgentComponent
from lfx.schema import Message


class TestCSVAgentComponent:
    @pytest.fixture(autouse=True)
    def _unrestricted_file_access(self):
        """These tests exercise agent mechanics with local paths; opt out of file containment."""
        settings = MagicMock()
        settings.settings.restrict_local_file_access = False
        with patch("lfx.utils.file_path_security.get_settings_service", return_value=settings):
            yield

    @pytest.fixture
    def component_class(self):
        """Return the component class to test."""
        return CSVAgentComponent

    @pytest.fixture
    def model_value(self):
        """Return a valid ModelInput value for tests."""
        return [
            {
                "name": "gpt-4o",
                "provider": "OpenAI",
                "icon": "OpenAI",
                "metadata": {
                    "model_class": "ChatOpenAI",
                    "model_name_param": "model",
                    "api_key_param": "api_key",
                },
            }
        ]

    @pytest.fixture
    def default_kwargs(self, model_value):
        """Return the default kwargs for the component."""
        return {
            "model": model_value,
            "path": "/tmp/test.csv",
            "agent_type": "openai-tools",
            "input_value": "What is the sum of column A?",
        }

    @pytest.fixture
    def file_names_mapping(self):
        """Return the file names mapping for different versions."""
        return []

    @pytest.fixture
    def mock_langchain_experimental(self):
        """Mock langchain_experimental module to avoid requiring it as a dependency."""
        mock_create_csv_agent = MagicMock()
        mock_csv_base = MagicMock()
        mock_csv_base.create_csv_agent = mock_create_csv_agent
        mock_agent_toolkits = MagicMock()
        mock_agent_toolkits.csv = MagicMock()
        mock_agent_toolkits.csv.base = mock_csv_base
        mock_agents = MagicMock()
        mock_agents.agent_toolkits = mock_agent_toolkits
        mock_langchain_experimental = MagicMock()
        mock_langchain_experimental.agents = mock_agents

        with patch.dict(
            sys.modules,
            {
                "langchain_experimental": mock_langchain_experimental,
                "langchain_experimental.agents": mock_agents,
                "langchain_experimental.agents.agent_toolkits": mock_agent_toolkits,
                "langchain_experimental.agents.agent_toolkits.csv": mock_agent_toolkits.csv,
                "langchain_experimental.agents.agent_toolkits.csv.base": mock_csv_base,
            },
        ):
            yield mock_create_csv_agent

    def test_basic_setup(self, component_class, default_kwargs):
        """Test basic component initialization."""
        component = component_class()
        component.set_attributes(default_kwargs)
        assert component.agent_type == "openai-tools"
        assert component.input_value == "What is the sum of column A?"

    def test_path_message_input(self, component_class, model_value):
        """Test that path can be provided as Message object."""
        component = component_class()
        message = Message(text="/tmp/test.csv")
        component.set_attributes(
            {
                "model": model_value,
                "path": message,
                "agent_type": "openai-tools",
                "input_value": "test query",
            }
        )
        assert component._path() == "/tmp/test.csv"

    def test_path_string_input(self, component_class, model_value):
        """Test that path can be provided as string."""
        component = component_class()
        component.set_attributes(
            {
                "model": model_value,
                "path": "/tmp/test.csv",
                "agent_type": "openai-tools",
                "input_value": "test query",
            }
        )
        assert component._path() == "/tmp/test.csv"

    def test_get_local_path_with_local_file(self, component_class, model_value):
        """Test _get_local_path returns path as-is for local storage."""
        component = component_class()
        component.set_attributes(
            {
                "model": model_value,
                "path": "/tmp/test.csv",
                "agent_type": "openai-tools",
                "input_value": "test",
            }
        )

        # Mock settings to indicate local storage
        with patch("lfx.components.langchain_utilities.csv_agent.get_settings_service") as mock_get_settings:
            mock_settings = MagicMock()
            mock_settings.settings.storage_type = "local"
            mock_get_settings.return_value = mock_settings

            with component._get_local_path() as local_path:
                assert local_path == "/tmp/test.csv"
                # Should not have created temp file path
                assert not hasattr(component, "_temp_file_path")

    def test_get_local_path_with_s3_file(self, component_class, model_value):
        """Test _get_local_path downloads S3 files to temp."""
        component = component_class()
        s3_path = "flow_123/data.csv"
        component.set_attributes(
            {
                "model": model_value,
                "path": s3_path,
                "agent_type": "openai-tools",
                "input_value": "test",
            }
        )

        csv_content = b"col1,col2\n1,2\n3,4"

        # Mock S3 storage and read operations - real temp file creation and cleanup
        with (
            patch("lfx.components.langchain_utilities.csv_agent.get_settings_service") as mock_get_settings,
            patch(
                "lfx.components.langchain_utilities.csv_agent.read_file_bytes", new_callable=AsyncMock
            ) as mock_read_bytes,
        ):
            mock_settings = MagicMock()
            mock_settings.settings.storage_type = "s3"
            mock_get_settings.return_value = mock_settings
            mock_read_bytes.return_value = csv_content

            # Real temp file creation
            with component._get_local_path() as local_path:
                # Verify real temp file was created (use tempfile.gettempdir() for cross-platform)
                import tempfile

                temp_dir = tempfile.gettempdir()
                assert local_path.startswith(temp_dir)
                assert local_path.endswith(".csv")
                assert Path(local_path).exists()
                assert Path(local_path).read_bytes() == csv_content

            assert not Path(local_path).exists()

    def test_get_local_path_with_absolute_path_no_download(self, component_class, model_value):
        """Test that local files are used directly when storage is local."""
        component = component_class()

        # Create a real temp file to simulate existing local file
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write("col1,col2\n1,2")
            temp_file = f.name

        try:
            component.set_attributes(
                {
                    "model": model_value,
                    "path": temp_file,
                    "agent_type": "openai-tools",
                    "input_value": "test",
                }
            )

            # Mock settings to indicate local storage
            with patch("lfx.components.langchain_utilities.csv_agent.get_settings_service") as mock_get_settings:
                mock_settings = MagicMock()
                mock_settings.settings.storage_type = "local"
                mock_get_settings.return_value = mock_settings

                with component._get_local_path() as local_path:
                    # Should return original path without downloading
                    assert local_path == temp_file
                    assert not hasattr(component, "_temp_file_path")
        finally:
            Path(temp_file).unlink()

    def test_cleanup_ignores_paths_in_component_attributes(self, component_class, tmp_path):
        component = component_class()
        original = tmp_path / "document.csv"
        original.write_text("unchanged")
        component.set_attributes({"path": str(original)})
        component._temp_file_path = str(original)
        with patch("lfx.components.langchain_utilities.csv_agent.get_settings_service") as settings:
            settings.return_value.settings.storage_type = "local"
            with component._get_local_path() as local_path:
                assert Path(local_path) == original
        assert original.read_text() == "unchanged"
        assert not hasattr(component, "_cleanup_temp_file")

    def test_build_agent_response_with_local_file(self, component_class, model_value, mock_langchain_experimental):
        """Test build_agent_response with local CSV file."""
        component = component_class()
        callbacks = [BaseCallbackHandler()]

        # Create a real CSV file
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write("col1,col2\n1,a\n2,b")
            csv_file = f.name

        try:
            component.set_attributes(
                {
                    "model": model_value,
                    "path": csv_file,
                    "agent_type": "openai-tools",
                    "input_value": "What is the sum?",
                    "verbose": False,
                    "handle_parsing_errors": True,
                    "pandas_kwargs": {},
                }
            )

            # Mock settings and LangChain agent
            with (
                patch("lfx.components.langchain_utilities.csv_agent.get_settings_service") as mock_get_settings,
                patch.object(component, "_get_llm", return_value=MagicMock()),
                patch.object(component, "get_langchain_callbacks", return_value=callbacks),
            ):
                mock_create_agent = mock_langchain_experimental
                mock_settings = MagicMock()
                mock_settings.settings.storage_type = "local"
                mock_get_settings.return_value = mock_settings

                mock_agent = MagicMock()
                mock_agent.invoke.return_value = {"output": "The sum is 3"}
                mock_create_agent.return_value = mock_agent

                component._temp_file_path = csv_file
                result = component.build_agent_response()
                assert Path(csv_file).is_file()

                assert isinstance(result, Message)
                assert result.text == "The sum is 3"
                assert mock_agent.invoke.call_args.kwargs["config"]["callbacks"] == callbacks
                mock_create_agent.assert_called_once()
                # Verify real file was passed
                call_kwargs = mock_create_agent.call_args[1]
                assert call_kwargs["path"] == csv_file
        finally:
            Path(csv_file).unlink()

    def test_build_agent_response_with_s3_file(self, component_class, model_value, mock_langchain_experimental):
        """Test build_agent_response with S3 CSV file (downloads to temp)."""
        component = component_class()
        component.set_attributes(
            {
                "model": model_value,
                "path": "flow_123/data.csv",
                "agent_type": "openai-tools",
                "input_value": "What is the total?",
                "verbose": False,
                "handle_parsing_errors": True,
                "pandas_kwargs": {},
            }
        )

        csv_content = b"col1,col2\n1,2\n3,4"

        # Mock S3 settings, storage read, and LangChain agent creation
        with (
            patch("lfx.components.langchain_utilities.csv_agent.get_settings_service") as mock_get_settings,
            patch(
                "lfx.components.langchain_utilities.csv_agent.read_file_bytes", new_callable=AsyncMock
            ) as mock_read_bytes,
            patch.object(component, "_get_llm", return_value=MagicMock()),
        ):
            mock_create_agent = mock_langchain_experimental
            mock_settings = MagicMock()
            mock_settings.settings.storage_type = "s3"
            mock_get_settings.return_value = mock_settings
            mock_read_bytes.return_value = csv_content

            mock_agent = MagicMock()
            mock_agent.invoke.return_value = {"output": "The total is 10"}
            mock_create_agent.return_value = mock_agent

            result = component.build_agent_response()

            assert isinstance(result, Message)
            assert result.text == "The total is 10"

            # Verify agent was created with real temp file path
            mock_create_agent.assert_called_once()
            call_kwargs = mock_create_agent.call_args[1]
            created_path = call_kwargs["path"]
            import tempfile

            temp_dir = tempfile.gettempdir()
            assert created_path.startswith(temp_dir)
            assert created_path.endswith(".csv")
            # Temp file should be cleaned up after execution
            assert not Path(created_path).exists()

    @pytest.mark.parametrize("output", ["build_agent", "build_agent_response"])
    @pytest.mark.parametrize("as_message", [False, True])
    def test_s3_csv_preserves_gzip_inference(
        self, component_class, default_kwargs, mock_langchain_experimental, output, as_message
    ):
        key = "flow_123/report.csv.gz"
        component = component_class()
        source = Message(text=key) if as_message else key
        component.set_attributes({**default_kwargs, "path": source, "pandas_kwargs": {}})

        def load_csv(*, path, pandas_kwargs, **_kwargs):
            frame = pd.read_csv(path, **pandas_kwargs)
            assert frame["amount"].tolist() == [2, 3]
            return mock_langchain_experimental.return_value

        mock_langchain_experimental.side_effect = load_csv
        mock_langchain_experimental.return_value.invoke.return_value = {"output": "5"}
        with (
            patch("lfx.components.langchain_utilities.csv_agent.get_settings_service") as settings,
            patch("lfx.components.langchain_utilities.csv_agent.read_file_bytes", new_callable=AsyncMock) as read,
            patch.object(component, "_get_llm", return_value=MagicMock()),
        ):
            settings.return_value.settings.storage_type = "s3"
            read.return_value = gzip.compress(b"amount\n2\n3\n")
            getattr(component, output)()

        read.assert_awaited_once_with(key, resolve_path=component._confine_local_path)
        local_path = Path(mock_langchain_experimental.call_args.kwargs["path"])
        assert local_path.parent.parent == Path(tempfile.gettempdir())
        assert not local_path.parent.exists()

    def test_build_agent_response_cleans_up_on_error(self, component_class, model_value, mock_langchain_experimental):
        """Test that temp file is cleaned up even when agent execution fails."""
        component = component_class()
        component.set_attributes(
            {
                "model": model_value,
                "path": "flow_123/data.csv",
                "agent_type": "openai-tools",
                "input_value": "test",
                "verbose": False,
                "handle_parsing_errors": True,
                "pandas_kwargs": {},
            }
        )

        csv_content = b"col1\n1\n2"

        with (
            patch("lfx.components.langchain_utilities.csv_agent.get_settings_service") as mock_get_settings,
            patch(
                "lfx.components.langchain_utilities.csv_agent.read_file_bytes", new_callable=AsyncMock
            ) as mock_read_bytes,
            patch.object(component, "_get_llm", return_value=MagicMock()),
        ):
            mock_create_agent = mock_langchain_experimental
            mock_create_agent.side_effect = Exception("Agent creation failed")
            mock_settings = MagicMock()
            mock_settings.settings.storage_type = "s3"
            mock_get_settings.return_value = mock_settings
            mock_read_bytes.return_value = csv_content

            with pytest.raises(Exception, match="Agent creation failed"):
                component.build_agent_response()

            assert not Path(mock_create_agent.call_args.kwargs["path"]).exists()

    def test_build_agent(self, component_class, model_value, mock_langchain_experimental, monkeypatch):
        """Test build_agent method with allow_dangerous_code explicitly set."""
        # The stdout chain markers follow LANGCHAIN_VERBOSE (off by default), not the
        # component's verbose input -- see resolve_agent_verbose(). Ensure it's unset so
        # the default-off assertion below is deterministic.
        monkeypatch.delenv("LANGCHAIN_VERBOSE", raising=False)
        component = component_class()

        # Create real CSV file
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write("col1,col2\n1,a\n2,b")
            csv_file = f.name

        try:
            component.set_attributes(
                {
                    "model": model_value,
                    "path": csv_file,
                    "agent_type": "openai-tools",
                    "input_value": "test",
                    "verbose": True,
                    "handle_parsing_errors": False,
                    "pandas_kwargs": {"encoding": "utf-8"},
                    "allow_dangerous_code": True,  # Explicitly enable for this test
                }
            )

            with (
                patch("lfx.components.langchain_utilities.csv_agent.get_settings_service") as mock_get_settings,
                patch.object(component, "_get_llm", return_value=MagicMock()),
            ):
                mock_create_agent = mock_langchain_experimental
                mock_settings = MagicMock()
                mock_settings.settings.storage_type = "local"
                mock_get_settings.return_value = mock_settings

                mock_agent = MagicMock()
                mock_create_agent.return_value = mock_agent

                agent = component.build_agent()

                assert agent == mock_agent
                mock_create_agent.assert_called_once()
                call_kwargs = mock_create_agent.call_args[1]
                # Default off despite the component's verbose=True input: the stdout chain
                # markers are gated on LANGCHAIN_VERBOSE now (issue #13662).
                assert call_kwargs["verbose"] is False
                assert call_kwargs["allow_dangerous_code"] is True
                assert call_kwargs["handle_parsing_errors"] is False
                assert call_kwargs["pandas_kwargs"] == {"encoding": "utf-8"}
                assert call_kwargs["path"] == csv_file
        finally:
            Path(csv_file).unlink()

    def test_security_default_safe_no_warning(self, component_class, model_value, mock_langchain_experimental):
        """Test that allow_dangerous_code defaults to False and no warning is logged."""
        component = component_class()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write("col1,col2\n1,a\n2,b")
            csv_file = f.name

        try:
            # Don't set allow_dangerous_code - should default to False
            component.set_attributes(
                {
                    "model": model_value,
                    "path": csv_file,
                    "agent_type": "openai-tools",
                    "input_value": "test",
                    "verbose": False,
                    "handle_parsing_errors": True,
                    "pandas_kwargs": {},
                }
            )

            with (
                patch("lfx.components.langchain_utilities.csv_agent.get_settings_service") as mock_get_settings,
                patch.object(component, "_get_llm", return_value=MagicMock()),
            ):
                mock_create_agent = mock_langchain_experimental
                mock_settings = MagicMock()
                mock_settings.settings.storage_type = "local"
                mock_get_settings.return_value = mock_settings

                mock_agent = MagicMock()
                mock_agent.invoke.return_value = {"output": "Safe result"}
                mock_create_agent.return_value = mock_agent

                result = component.build_agent_response()

                # Verify the agent was created with allow_dangerous_code=False
                mock_create_agent.assert_called_once()
                call_kwargs = mock_create_agent.call_args[1]
                assert call_kwargs["allow_dangerous_code"] is False

                assert isinstance(result, Message)
                assert result.text == "Safe result"
        finally:
            Path(csv_file).unlink()

    def test_security_explicit_disable_no_warning(self, component_class, model_value, mock_langchain_experimental):
        """Test that explicitly setting allow_dangerous_code=False works and no warning is logged."""
        component = component_class()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write("col1,col2\n1,a\n2,b")
            csv_file = f.name

        try:
            # Explicitly disable dangerous code
            component.set_attributes(
                {
                    "model": model_value,
                    "path": csv_file,
                    "agent_type": "openai-tools",
                    "input_value": "test",
                    "verbose": False,
                    "handle_parsing_errors": True,
                    "pandas_kwargs": {},
                    "allow_dangerous_code": False,  # Explicitly disabled
                }
            )

            with (
                patch("lfx.components.langchain_utilities.csv_agent.get_settings_service") as mock_get_settings,
                patch.object(component, "_get_llm", return_value=MagicMock()),
            ):
                mock_create_agent = mock_langchain_experimental
                mock_settings = MagicMock()
                mock_settings.settings.storage_type = "local"
                mock_get_settings.return_value = mock_settings

                mock_agent = MagicMock()
                mock_agent.invoke.return_value = {"output": "Safe result"}
                mock_create_agent.return_value = mock_agent

                result = component.build_agent_response()

                # Verify the agent was created with allow_dangerous_code=False
                mock_create_agent.assert_called_once()
                call_kwargs = mock_create_agent.call_args[1]
                assert call_kwargs["allow_dangerous_code"] is False

                assert isinstance(result, Message)
                assert result.text == "Safe result"
        finally:
            Path(csv_file).unlink()

    def test_security_explicit_enable_with_warning(self, component_class, model_value, mock_langchain_experimental):
        """Test that allow_dangerous_code=True works and logs security warning."""
        component = component_class()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write("col1,col2\n1,a\n2,b")
            csv_file = f.name

        try:
            # Explicitly enable dangerous code
            component.set_attributes(
                {
                    "model": model_value,
                    "path": csv_file,
                    "agent_type": "openai-tools",
                    "input_value": "test",
                    "verbose": False,
                    "handle_parsing_errors": True,
                    "pandas_kwargs": {},
                    "allow_dangerous_code": True,  # Explicitly enabled
                }
            )

            with (
                patch("lfx.components.langchain_utilities.csv_agent.get_settings_service") as mock_get_settings,
                patch.object(component, "_get_llm", return_value=MagicMock()),
            ):
                mock_create_agent = mock_langchain_experimental
                mock_settings = MagicMock()
                mock_settings.settings.storage_type = "local"
                mock_get_settings.return_value = mock_settings

                mock_agent = MagicMock()
                mock_agent.invoke.return_value = {"output": "Result with code execution"}
                mock_create_agent.return_value = mock_agent

                result = component.build_agent_response()

                # Verify the agent was created with allow_dangerous_code=True
                mock_create_agent.assert_called_once()
                call_kwargs = mock_create_agent.call_args[1]
                assert call_kwargs["allow_dangerous_code"] is True

                assert isinstance(result, Message)
                assert result.text == "Result with code execution"
        finally:
            Path(csv_file).unlink()


class TestCSVAgentRestrictedLocalFileAccess:
    """LANGFLOW_RESTRICT_LOCAL_FILE_ACCESS must apply on the S3 branch as well.

    Under S3 storage the shared reader falls back to a direct disk read for absolute paths
    that really exist (#13798). Without confinement that turns the tenant-controlled ``path``
    field into an arbitrary local file read on exactly the deployments that opted into the
    hardening flag.
    """

    @staticmethod
    def _restricted_env(config_dir: Path, storage_type: str = "s3"):
        settings = MagicMock()
        settings.settings.storage_type = storage_type
        settings.settings.restrict_local_file_access = True
        settings.settings.config_dir = str(config_dir)
        settings.settings.database_url = ""
        return (
            patch("lfx.components.langchain_utilities.csv_agent.get_settings_service", return_value=settings),
            patch("lfx.base.data.storage_utils.get_settings_service", return_value=settings),
            patch("lfx.utils.file_path_security.get_settings_service", return_value=settings),
        )

    @staticmethod
    def _component(path: str):
        component = CSVAgentComponent()
        component.set_attributes({"llm": MagicMock(), "path": path, "agent_type": "openai-tools"})
        component._user_id = "user-id"
        return component

    @pytest.mark.parametrize("storage_type", ["s3", "local"])
    def test_out_of_scope_path_is_denied(self, tmp_path, storage_type):
        """The S3 branch must refuse the same path the local branch already refuses."""
        from lfx.utils.file_path_security import LocalFileAccessError

        config_dir = tmp_path / "config"
        (config_dir / "user-id").mkdir(parents=True)
        outside = tmp_path / "outside.csv"
        outside.write_text("col\nvalue\n")

        component = self._component(str(outside))
        patches = self._restricted_env(config_dir, storage_type)
        for p in patches:
            p.start()
        try:
            with pytest.raises(LocalFileAccessError), component._get_local_path():
                pytest.fail("Out-of-scope path was accepted")
        finally:
            for p in patches:
                p.stop()

    def test_in_scope_path_still_readable_under_s3(self, tmp_path):
        """A file inside the caller's storage scope is still served."""
        config_dir = tmp_path / "config"
        scope_dir = config_dir / "user-id"
        scope_dir.mkdir(parents=True)
        allowed = scope_dir / "data.csv"
        allowed.write_text("col\nvalue\n")

        component = self._component(str(allowed))
        patches = self._restricted_env(config_dir)
        for p in patches:
            p.start()
        try:
            with component._get_local_path() as local_path:
                assert Path(local_path).read_text() == "col\nvalue\n"
        finally:
            for p in patches:
                p.stop()
