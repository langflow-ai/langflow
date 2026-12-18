import ast
from textwrap import dedent

import pytest
from lfx.custom.eval import eval_custom_component_code
from lfx.custom.validate import (
    _get_module_fallbacks,
    _rebuild_source_defined_models,
    _resolve_attribute,
    create_class,
    create_function,
    execute_function,
    extract_class_name,
    prepare_global_scope,
)
from pydantic import BaseModel, PydanticUserError, ValidationError


@pytest.mark.asyncio
async def test_eval_custom_component_code_supports_module_level_async_helpers():
    code = dedent("""
from lfx.custom import Component

async def async_helper():
    return "async helper result"

class AsyncHelperComponent(Component):
    async def run(self):
        return await async_helper()
    """)

    component_class = eval_custom_component_code(code)

    assert await component_class().run() == "async helper result"


def test_importing_langflow_module_in_lfx():
    code = dedent("""from langflow.custom import   Component
class TestComponent(Component):
    def some_method(self):
        pass
    """)
    result = create_class(code, "TestComponent")
    assert result.__name__ == "TestComponent"


def test_importing_langflow_logging_in_lfx():
    """Test that langflow.logging can be imported in lfx context without errors."""
    code = dedent("""
from langflow.logging import logger, configure
from langflow.custom import Component

class TestLoggingComponent(Component):
    def some_method(self):
        # Test that both logger and configure work
        configure(log_level="INFO")
        logger.info("Test message from component")
        return "success"
    """)
    result = create_class(code, "TestLoggingComponent")
    assert result.__name__ == "TestLoggingComponent"


def test_create_class_future_annotations_with_type_checking():
    """Regression test for issue #12776.

     `from __future__ import annotations` must act as a compiler directive so that TYPE_CHECKING-only
    imports don't raise NameError at classdefinition time.
    """
    code = dedent("""
from __future__ import annotations
from typing import TYPE_CHECKING
from langflow.custom import Component

if TYPE_CHECKING:
    from typing import List

class TypeCheckingComponent(Component):
    display_name = "Test"

    def build(self, value: List[str]) -> str:
        return str(value)
    """)
    result = create_class(code, "TypeCheckingComponent")
    assert result.__name__ == "TypeCheckingComponent"
    # With PEP 563 active, annotations should be stored as strings rather than evaluated
    hints = result.build.__annotations__
    assert hints.get("value") == "List[str]"
    assert hints.get("return") == "str"


def test_execute_function_supports_aliased_dotted_imports():
    code = dedent("""
import urllib.request as request

def to_url(path):
    return request.pathname2url(path)
""")
    assert execute_function(code, "to_url", "folder name/file.txt") == "folder%20name/file.txt"


def test_execute_function_supports_non_aliased_dotted_imports():
    """Regression test: `import urllib.request` then using `urllib.request.X` in execute_function."""
    code = dedent("""
import urllib.request

def to_url(path):
    return urllib.request.pathname2url(path)
""")
    assert execute_function(code, "to_url", "folder name/file.txt") == "folder%20name/file.txt"


def test_execute_function_supports_deep_dotted_imports():
    """Ensure 3+ level dotted imports work (e.g., import xml.etree.ElementTree)."""
    code = dedent("""
import xml.etree.ElementTree

def make_root(tag):
    return xml.etree.ElementTree.Element(tag).tag
""")
    assert execute_function(code, "make_root", "root") == "root"


def test_create_function_supports_dotted_imports():
    code = dedent("""
import urllib.request

def to_url(path):
    return urllib.request.pathname2url(path)
""")
    func = create_function(code, "to_url")
    assert func("folder name/file.txt") == "folder%20name/file.txt"


def test_prepare_global_scope_keeps_top_level_package_for_dotted_imports():
    module = ast.parse(
        dedent("""
import urllib.request

def to_url(path):
    return urllib.request.pathname2url(path)
""")
    )
    scope = prepare_global_scope(module)

    assert "urllib" in scope
    assert scope["urllib"].request.pathname2url("folder name/file.txt") == "folder%20name/file.txt"


def test_prepare_global_scope_supports_aliased_from_imports():
    """Regression test: `from X import Y as Z` must bind Z in scope, not Y."""
    module = ast.parse(
        dedent("""
from urllib.request import pathname2url as to_url_path

def to_url(path):
    return to_url_path(path)
""")
    )
    scope = prepare_global_scope(module)

    assert "to_url_path" in scope
    assert "pathname2url" not in scope
    assert scope["to_url_path"]("folder name/file.txt") == "folder%20name/file.txt"


def test_create_class_supports_aliased_from_imports():
    """End-to-end: a component using `from X import Y as Z` should load and Z is usable."""
    code = dedent("""
from urllib.request import pathname2url as to_url_path
from lfx.custom import Component

class AliasedImportComponent(Component):
    def to_url(self, path):
        return to_url_path(path)
""")
    cls = create_class(code, "AliasedImportComponent")
    assert cls.__name__ == "AliasedImportComponent"
    assert cls().to_url("folder name/file.txt") == "folder%20name/file.txt"


# ---------------------------------------------------------------------------
# _get_module_fallbacks
# ---------------------------------------------------------------------------
class TestGetModuleFallbacks:
    def test_no_fallback_for_unrelated_module(self):
        assert _get_module_fallbacks("requests") == ["requests"]

    def test_langflow_falls_back_to_lfx(self):
        result = _get_module_fallbacks("langflow.custom")
        assert result == ["langflow.custom", "lfx.custom"]

    def test_langflow_deep_path(self):
        result = _get_module_fallbacks("langflow.custom.validate")
        assert result == ["langflow.custom.validate", "lfx.custom.validate"]

    def test_langchain_falls_back_to_langchain_classic(self):
        result = _get_module_fallbacks("langchain.memory")
        assert result == ["langchain.memory", "langchain_classic.memory"]

    def test_langchain_deep_path(self):
        result = _get_module_fallbacks("langchain.chains.base")
        assert result == ["langchain.chains.base", "langchain_classic.chains.base"]

    def test_langchain_community_not_remapped(self):
        assert _get_module_fallbacks("langchain_community.tools") == ["langchain_community.tools"]

    def test_langchain_core_not_remapped(self):
        assert _get_module_fallbacks("langchain_core.messages") == ["langchain_core.messages"]

    def test_bare_langchain_no_fallback(self):
        assert _get_module_fallbacks("langchain") == ["langchain"]

    def test_bare_langflow_no_fallback(self):
        assert _get_module_fallbacks("langflow") == ["langflow"]

    def test_only_first_occurrence_replaced(self):
        result = _get_module_fallbacks("langchain.langchain.nested")
        assert result == ["langchain.langchain.nested", "langchain_classic.langchain.nested"]

    def test_original_always_first(self):
        """The original module is always tried first."""
        for name in ["langflow.custom", "langchain.agents", "requests"]:
            assert _get_module_fallbacks(name)[0] == name


# ---------------------------------------------------------------------------
# _resolve_attribute
# ---------------------------------------------------------------------------
class TestResolveAttribute:
    # -- attributes that exist in langchain 1.0 (no fallback needed) --

    def test_resolves_existing_attribute(self):
        import langchain.agents as mod

        result = _resolve_attribute(mod, "langchain.agents", "create_react_agent")
        assert result is not None

    def test_resolves_existing_tool_attribute(self):
        import langchain.tools as mod

        result = _resolve_attribute(mod, "langchain.tools", "tool")
        assert callable(result)

    # -- attributes removed in langchain 1.0 (attribute-level fallback) --

    def test_falls_back_for_agent_executor(self):
        import langchain.agents as mod
        from langchain_classic.agents import AgentExecutor

        result = _resolve_attribute(mod, "langchain.agents", "AgentExecutor")
        assert result is AgentExecutor

    def test_falls_back_for_base_single_action_agent(self):
        import langchain.agents as mod
        from langchain_classic.agents import BaseSingleActionAgent

        result = _resolve_attribute(mod, "langchain.agents", "BaseSingleActionAgent")
        assert result is BaseSingleActionAgent

    def test_falls_back_for_structured_tool(self):
        import langchain.tools as mod
        from langchain_classic.tools import StructuredTool

        result = _resolve_attribute(mod, "langchain.tools", "StructuredTool")
        assert result is StructuredTool

    # -- non-langchain modules should not fall back --

    def test_no_fallback_for_non_langchain_module(self):
        import os

        with pytest.raises(ImportError, match="Cannot import name 'nonexistent'"):
            _resolve_attribute(os, "os", "nonexistent")

    def test_no_fallback_for_langchain_core(self):
        """langchain_core is not remapped to langchain_classic."""
        import langchain_core.messages as mod

        with pytest.raises((ImportError, AttributeError)):
            _resolve_attribute(mod, "langchain_core.messages", "TotallyFakeClass")

    # -- truly missing attributes should still raise --

    def test_missing_attribute_in_both_raises(self):
        import langchain.agents as mod

        with pytest.raises((ImportError, AttributeError, ModuleNotFoundError)):
            _resolve_attribute(mod, "langchain.agents", "CompletelyFakeClassName")


# ---------------------------------------------------------------------------
# create_class backwards compatibility (end-to-end through prepare_global_scope)
# ---------------------------------------------------------------------------
class TestLangchainClassicBackwardsCompat:
    """Test that old flows with pre-1.0 langchain imports still load."""

    # -- removed modules (module-level fallback) --

    def test_from_langchain_memory(self):
        code = dedent("""
from langchain.memory import ConversationBufferMemory
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return ConversationBufferMemory
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    def test_from_langchain_schema(self):
        code = dedent("""
from langchain.schema import AgentAction
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return AgentAction
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    def test_from_langchain_chains(self):
        code = dedent("""
from langchain.chains.base import Chain
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return Chain
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    def test_from_langchain_callbacks(self):
        code = dedent("""
from langchain.callbacks.base import BaseCallbackHandler
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return BaseCallbackHandler
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    def test_from_langchain_llms(self):
        code = dedent("""
from langchain.llms.base import BaseLLM
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return BaseLLM
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    def test_from_langchain_prompts(self):
        code = dedent("""
from langchain.prompts import PromptTemplate
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return PromptTemplate
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    def test_from_langchain_output_parsers(self):
        code = dedent("""
from langchain.output_parsers import PydanticOutputParser
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return PydanticOutputParser
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    def test_from_langchain_text_splitter(self):
        code = dedent("""
from langchain.text_splitter import RecursiveCharacterTextSplitter
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return RecursiveCharacterTextSplitter
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    def test_from_langchain_document_loaders(self):
        code = dedent("""
from langchain.document_loaders.base import BaseLoader
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return BaseLoader
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    def test_from_langchain_retrievers(self):
        code = dedent("""
from langchain.retrievers import ContextualCompressionRetriever
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return ContextualCompressionRetriever
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    def test_from_langchain_vectorstores(self):
        code = dedent("""
from langchain.vectorstores.base import VectorStore
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return VectorStore
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    # -- existing modules with removed attributes (attribute-level fallback) --

    def test_from_langchain_agents_agent_executor(self):
        code = dedent("""
from langchain.agents import AgentExecutor
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return AgentExecutor
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    def test_from_langchain_tools_structured_tool(self):
        code = dedent("""
from langchain.tools import StructuredTool
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return StructuredTool
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    # -- multiple imports from the same removed module --

    def test_multiple_imports_from_removed_module(self):
        code = dedent("""
from langchain.schema import AgentAction, AgentFinish
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return AgentAction, AgentFinish
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    # -- mixing old and new imports in the same component --

    def test_mixed_old_and_new_imports(self):
        code = dedent("""
from langchain.agents import create_react_agent
from langchain.memory import ConversationBufferMemory
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return create_react_agent, ConversationBufferMemory
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    # -- langchain 1.0 native imports still work --

    def test_langchain_1_0_agents_import(self):
        code = dedent("""
from langchain.agents import create_react_agent
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return create_react_agent
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    def test_langchain_1_0_tools_import(self):
        code = dedent("""
from langchain.tools import tool
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return tool
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"

    # -- langchain_core imports are not affected --

    def test_langchain_core_import_unaffected(self):
        code = dedent("""
from langchain_core.messages import HumanMessage
from langflow.custom import Component

class Comp(Component):
    def run(self):
        return HumanMessage
        """)
        result = create_class(code, "Comp")
        assert result.__name__ == "Comp"


class TestExtractClassName:
    """The class name lookup is cached per exact source text."""

    SOURCE = """\
from lfx.custom import Component

class Helper:
    pass

class Greeter(Component):
    pass
"""

    def setup_method(self):
        extract_class_name.cache_clear()

    def teardown_method(self):
        extract_class_name.cache_clear()

    def test_name_is_extracted_and_cached(self):
        first = extract_class_name(self.SOURCE)
        second = extract_class_name(self.SOURCE)

        assert first == "Greeter"
        assert second is first
        assert extract_class_name.cache_info().hits == 1

    def test_modified_source_is_parsed_again(self):
        extract_class_name(self.SOURCE)
        modified = self.SOURCE.replace("class Greeter(Component)", "class Farewell(Component)")

        assert extract_class_name(modified) == "Farewell"

    def test_cache_capacity_and_lru_eviction(self):
        capacity = 128
        sources = [self.SOURCE.replace("Greeter", f"Component{i}") for i in range(capacity + 1)]
        for i, source in enumerate(sources[:-1]):
            assert extract_class_name(source) == f"Component{i}"

        info = extract_class_name.cache_info()
        assert info.maxsize == capacity
        assert info.currsize == capacity
        assert info.misses == capacity

        # Refresh the oldest entry so the second entry becomes least recently used.
        assert extract_class_name(sources[0]) == "Component0"
        assert extract_class_name(sources[-1]) == f"Component{capacity}"
        assert extract_class_name.cache_info().currsize == capacity
        assert extract_class_name.cache_info().misses == capacity + 1

        # The refreshed entry and newest entry are still hits after overflowing the cache.
        assert extract_class_name(sources[0]) == "Component0"
        assert extract_class_name(sources[-1]) == f"Component{capacity}"
        assert extract_class_name.cache_info().hits == 3
        assert extract_class_name.cache_info().misses == capacity + 1

        # The evicted entry is parsed again without growing the cache.
        assert extract_class_name(sources[1]) == "Component1"
        assert extract_class_name.cache_info().misses == capacity + 2
        assert extract_class_name.cache_info().currsize == capacity

    @pytest.mark.parametrize(
        ("code", "error"),
        [("def broken(:\n", ValueError), ("class Helper:\n    pass\n", TypeError)],
    )
    def test_errors_are_raised_on_every_call(self, code, error):
        for _ in range(2):
            with pytest.raises(error):
                extract_class_name(code)

        assert extract_class_name.cache_info().misses == 2
        assert extract_class_name.cache_info().currsize == 0


class TestSourceDefinedPydanticModels:
    """Pydantic models in component source resolve annotations against the source's imports."""

    SOURCE = dedent("""
from typing import Any

from pydantic import BaseModel, Field

from lfx.custom import Component


class ModuleSchema(BaseModel):
    query: str
    params: dict[str, Any] = Field(default_factory=dict)
    child: "LaterSchema | None" = None


class LaterSchema(BaseModel):
    tags: list[Any] = Field(default_factory=list)


class SchemaComponent(Component):
    display_name = "Schema Component"

    class NestedSchema(BaseModel):
        params: dict[str, Any]

    def build(self) -> str:
        return "ok"
    """)

    @pytest.mark.parametrize("prefix", ["", "from __future__ import annotations\n"])
    def test_should_validate_module_level_and_nested_models_when_they_use_imported_names(self, prefix):
        component_class = create_class(prefix + self.SOURCE, "SchemaComponent")
        module_schema = component_class.build.__globals__["ModuleSchema"]

        instance = module_schema.model_validate({"query": "q", "params": {"a": 1}, "child": {"tags": [1, "x"]}})
        nested = component_class.NestedSchema.model_validate({"params": {"b": [2]}})

        assert instance.params == {"a": 1}
        assert instance.child.tags == [1, "x"]
        assert nested.params == {"b": [2]}

    def test_should_reject_invalid_input_when_model_is_rebuilt(self):
        component_class = create_class(self.SOURCE, "SchemaComponent")

        with pytest.raises(ValidationError):
            component_class.NestedSchema.model_validate({"params": "not-a-dict"})

    def test_should_leave_only_the_broken_model_incomplete_when_an_annotation_is_undefined(self):
        code = self.SOURCE.replace("params: dict[str, Any]\n\n    def", "params: MissingName\n\n    def")
        component_class = create_class(code, "SchemaComponent")
        module_schema = component_class.build.__globals__["ModuleSchema"]

        assert module_schema.model_validate({"query": "q"}).params == {}
        assert component_class.NestedSchema.__pydantic_complete__ is False
        with pytest.raises(PydanticUserError, match="MissingName"):
            component_class.NestedSchema.model_validate({"params": {}})

    def test_should_skip_rebuild_when_namespace_has_no_module_name(self):
        class Incomplete(BaseModel):
            value: "NotYetDefined"  # noqa: F821

        _rebuild_source_defined_models({"Incomplete": Incomplete})

        assert Incomplete.__pydantic_complete__ is False
