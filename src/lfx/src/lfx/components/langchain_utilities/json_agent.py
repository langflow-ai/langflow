import contextlib
import tempfile
from collections.abc import Generator
from pathlib import Path

import yaml
from langchain_classic.agents import AgentExecutor

from lfx.base.agents.agent import LCAgentComponent
from lfx.base.data.storage_utils import read_file_bytes
from lfx.inputs.inputs import FileInput, HandleInput
from lfx.services.deps import get_settings_service
from lfx.utils.async_helpers import run_until_complete
from lfx.utils.file_path_security import component_file_access_scopes, enforce_local_file_access


class JsonAgentComponent(LCAgentComponent):
    display_name = "JsonAgent"
    description = "Construct a json agent from an LLM and tools."
    name = "JsonAgent"
    legacy: bool = True

    inputs = [
        *LCAgentComponent.get_base_inputs(),
        HandleInput(
            name="llm",
            display_name="Language Model",
            input_types=["LanguageModel"],
            required=True,
        ),
        FileInput(
            name="path",
            display_name="File Path",
            file_types=["json", "yaml", "yml"],
            required=True,
        ),
    ]

    @contextlib.contextmanager
    def _get_local_path(self) -> Generator[Path]:
        """Keep a downloaded file alive only while LangChain reads it."""
        file_path = self.path
        settings = get_settings_service().settings

        # If using S3 storage, download the file to temp
        if settings.storage_type == "s3":
            # Download from S3 to temp file. A genuine absolute local path is read from disk
            # instead of S3 (#13798), so hand the reader the same scoped confinement the
            # local-storage branch below applies.
            file_bytes = run_until_complete(read_file_bytes(file_path, resolve_path=self._confine_local_path))

            suffix = Path(file_path).suffix
            filename = "data" + suffix if suffix in {".yaml", ".yml"} else "data.json"
            with tempfile.TemporaryDirectory() as directory:
                local_path = Path(directory) / filename
                local_path.write_bytes(file_bytes)
                yield local_path
        else:
            yield Path(self._confine_local_path(file_path))

    def _confine_local_path(self, path: str) -> str:
        """Confine a tenant-controlled local path to this component's storage scope."""
        return str(enforce_local_file_access(Path(path), scope_ids=component_file_access_scopes(self)))

    def build_agent(self) -> AgentExecutor:
        """Build the JSON agent executor."""
        try:
            from langchain_community.agent_toolkits import create_json_agent
            from langchain_community.agent_toolkits.json.toolkit import JsonToolkit
            from langchain_community.tools.json.tool import JsonSpec
        except ImportError as e:
            msg = "langchain-community is not installed. Please install it with `pip install langchain-community`."
            raise ImportError(msg) from e

        with self._get_local_path() as path:
            if path.suffix in {".yaml", ".yml"}:
                with path.open(encoding="utf-8") as file:
                    yaml_dict = yaml.safe_load(file)
                spec = JsonSpec(dict_=yaml_dict)
            else:
                spec = JsonSpec.from_file(str(path))

        toolkit = JsonToolkit(spec=spec)
        return create_json_agent(llm=self.llm, toolkit=toolkit, **self.get_agent_kwargs())
