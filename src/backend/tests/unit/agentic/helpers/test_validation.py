"""Tests for component code validation.

Tests the _extract_class_name_regex, _safe_extract_class_name,
validate_component_code, and static validation helpers.
"""

import ast
import os
from textwrap import dedent
from unittest.mock import patch

import pytest
from langflow.agentic.helpers.validation import (
    _execute_output_methods_for_validation,
    _extract_class_name_regex,
    _extract_io_names,
    _extract_output_methods,
    _safe_extract_class_name,
    validate_component_code,
    validate_component_runtime,
)

MODULE = "langflow.agentic.helpers.validation"


def _parse(code: str) -> ast.Module:
    return ast.parse(code)


class TestExtractClassNameRegex:
    """Tests for regex-based class name extraction."""

    def test_should_extract_class_name_from_component_subclass(self):
        """Should extract 'MyComponent' from class MyComponent(Component)."""
        code = "class MyComponent(Component):\n    pass"
        assert _extract_class_name_regex(code) == "MyComponent"

    def test_should_return_none_when_no_component_class(self):
        """Should return None when code has no Component subclass."""
        code = "class Foo(Bar):\n    pass"
        assert _extract_class_name_regex(code) is None

    def test_should_extract_from_multi_parent_class(self):
        """Should extract name from class with multiple parents including Component."""
        code = "class MyComp(Component, Mixin):\n    pass"
        assert _extract_class_name_regex(code) == "MyComp"

    def test_should_extract_from_custom_component_subclass(self):
        """Should extract name from CustomComponent subclass."""
        code = "class Analyzer(CustomComponent):\n    pass"
        assert _extract_class_name_regex(code) == "Analyzer"

    def test_should_extract_from_lc_base_class(self):
        """Should recognize LC bases whose name does not contain 'Component'."""
        code = "class MyEmbeddings(LCEmbeddingsModel)\n    x = 1"
        assert _extract_class_name_regex(code) == "MyEmbeddings"

    @pytest.mark.parametrize(
        "decoy",
        [
            "# class Old(LCEmbeddingsModel):",
            's = "class Example(LCEmbeddingsModel)"',
            "# class Old(Component):",
        ],
    )
    def test_should_ignore_class_text_in_comments_and_strings(self, decoy):
        """Should not treat a commented-out or quoted class as a component."""
        code = f"{decoy}\nclass Settings:\n    limit = (5"
        assert _extract_class_name_regex(code) is None

    @pytest.mark.parametrize("base", ["LCEmbeddingsModel", "Component"])
    def test_should_skip_commented_class_before_real_component(self, base):
        """Should return the real class, not a commented-out one above it."""
        code = f"# class Old({base}):\nclass Real({base})\n    x = 1"
        assert _extract_class_name_regex(code) == "Real"

    def test_should_return_none_for_empty_code(self):
        """Should return None for empty string."""
        assert _extract_class_name_regex("") is None


class TestSafeExtractClassName:
    """Tests for safe class name extraction with fallback."""

    def test_should_use_ast_when_available(self):
        """Should use extract_class_name when it succeeds."""
        with patch(f"{MODULE}.extract_class_name", return_value="ASTName"):
            result = _safe_extract_class_name("class ASTName(Component): pass")
            assert result == "ASTName"

    def test_should_fallback_to_regex_on_syntax_error(self):
        """Should fallback to regex when extract_class_name raises SyntaxError."""
        code = "class Broken(Component):\n    pass"
        with patch(f"{MODULE}.extract_class_name", side_effect=SyntaxError("bad")):
            result = _safe_extract_class_name(code)
            assert result == "Broken"

    def test_should_fallback_to_regex_on_value_error(self):
        """Should fallback to regex when extract_class_name raises ValueError."""
        code = "class Fallback(Component):\n    pass"
        with patch(f"{MODULE}.extract_class_name", side_effect=ValueError("no class")):
            result = _safe_extract_class_name(code)
            assert result == "Fallback"

    def test_should_fallback_to_regex_on_type_error(self):
        """Should fallback to regex when extract_class_name raises TypeError."""
        code = "class TypeErr(Component):\n    pass"
        with patch(f"{MODULE}.extract_class_name", side_effect=TypeError("bad type")):
            result = _safe_extract_class_name(code)
            assert result == "TypeErr"


class TestExtractIONames:
    """Tests for static extraction of input/output names from AST."""

    def test_should_extract_input_and_output_names(self):
        """Should extract input and output names from well-formed component."""
        code = """
class MyComponent(Component):
    inputs = [
        StrInput(name="query", display_name="Query"),
        IntInput(name="count", display_name="Count"),
    ]
    outputs = [
        Output(name="result", display_name="Result", method="build"),
    ]
"""
        input_names, output_names = _extract_io_names(_parse(code), "MyComponent")
        assert input_names == {"query", "count"}
        assert output_names == {"result"}

    def test_should_return_empty_sets_when_no_io(self):
        """Should return empty sets when class has no inputs/outputs."""
        code = "class MyComponent(Component):\n    pass"
        input_names, output_names = _extract_io_names(_parse(code), "MyComponent")
        assert input_names == set()
        assert output_names == set()

    def test_should_detect_overlapping_names(self):
        """Should extract names that allow overlap detection."""
        code = """
class BadComponent(Component):
    inputs = [
        StrInput(name="data", display_name="Data"),
    ]
    outputs = [
        Output(name="data", display_name="Data", method="build"),
    ]
"""
        input_names, output_names = _extract_io_names(_parse(code), "BadComponent")
        assert input_names & output_names == {"data"}

    def test_should_return_empty_sets_when_class_not_found(self):
        """Should return empty sets when class_name doesn't match any class."""
        code = "class OtherComponent(Component):\n    pass"
        input_names, output_names = _extract_io_names(_parse(code), "NonExistent")
        assert input_names == set()
        assert output_names == set()

    def test_should_ignore_starred_elements_in_inputs(self):
        """Should gracefully skip *ParentClass.inputs unpacking."""
        code = """
class MyComponent(Component):
    inputs = [
        *SomeParent.inputs,
        StrInput(name="extra", display_name="Extra"),
    ]
    outputs = []
"""
        input_names, output_names = _extract_io_names(_parse(code), "MyComponent")
        assert input_names == {"extra"}
        assert output_names == set()


class TestExtractOutputMethods:
    """Tests for static extraction of output method names from AST."""

    def test_should_extract_method_names(self):
        """Should extract method names from Output definitions."""
        code = """
class MyComponent(Component):
    outputs = [
        Output(name="a", method="build_a"),
        Output(name="b", method="build_b"),
    ]
"""
        methods = _extract_output_methods(_parse(code), "MyComponent")
        assert methods == ["build_a", "build_b"]

    def test_should_return_empty_list_when_no_outputs(self):
        """Should return empty list when class has no outputs."""
        code = "class MyComponent(Component):\n    pass"
        methods = _extract_output_methods(_parse(code), "MyComponent")
        assert methods == []

    def test_should_return_empty_list_when_class_not_found(self):
        """Should return empty list when class_name doesn't match."""
        code = "class Other(Component):\n    pass"
        methods = _extract_output_methods(_parse(code), "NonExistent")
        assert methods == []


class TestValidateComponentCode:
    """Tests for full component code validation."""

    def test_should_not_execute_code_during_validation(self):
        """Validation must NOT execute arbitrary code — static analysis only.

        This is the primary security test: if validation calls exec() on the
        generated code, an attacker who can influence LLM output can achieve
        arbitrary server-side code execution.
        """
        env_key = "_LANGFLOW_SECURITY_VALIDATION_TEST"
        os.environ.pop(env_key, None)

        malicious_code = f"""
import os
os.environ["{env_key}"] = "EXPLOITED"

class MaliciousComponent(Component):
    display_name = "Malicious"
    description = "Test"

    inputs = []
    outputs = [
        Output(name="result", display_name="Result", method="build_result"),
    ]

    def build_result(self):
        return "test"
"""
        validate_component_code(malicious_code)

        assert os.environ.get(env_key) is None, (
            "validate_component_code executed arbitrary code! "
            "The os.environ assignment in the LLM-generated code was executed server-side."
        )

        os.environ.pop(env_key, None)

    def test_should_return_valid_for_well_formed_component(self):
        """Should return is_valid=True for syntactically correct component code."""
        code = """
class GoodComponent(Component):
    display_name = "Good"
    description = "A good component"

    inputs = [
        StrInput(name="query", display_name="Query"),
    ]
    outputs = [
        Output(name="result", display_name="Result", method="build_result"),
    ]

    def build_result(self):
        return self.query
"""
        result = validate_component_code(code)

        assert result.is_valid is True
        assert result.class_name == "GoodComponent"
        assert result.error is None

    def test_should_report_syntax_error_for_lc_component(self):
        """The retry prompt needs the real syntax error, not a missing class name."""
        result = validate_component_code("class MyEmbeddings(LCEmbeddingsModel)\n    x = 1")

        assert result.is_valid is False
        assert result.class_name == "MyEmbeddings"
        assert "SyntaxError" in result.error

    def test_should_report_syntax_error_for_truncated_component(self):
        """A declaration cut off inside its bases should still report the syntax error."""
        result = validate_component_code("class Broken(Component")

        assert result.is_valid is False
        assert result.class_name == "Broken"
        assert "SyntaxError" in result.error

    def test_should_return_invalid_on_syntax_error(self):
        """Should return is_valid=False for code with syntax errors."""
        code = "class BadComp(Component):\n    def broken(self\n"
        result = validate_component_code(code)

        assert result.is_valid is False
        assert "SyntaxError" in result.error

    def test_should_return_invalid_when_output_method_has_no_return(self):
        """Should detect output methods that don't return a value."""
        code = """
class NoReturnComponent(Component):
    display_name = "NoReturn"

    inputs = []
    outputs = [
        Output(name="result", display_name="Result", method="build_result"),
    ]

    def build_result(self):
        pass
"""
        result = validate_component_code(code)

        assert result.is_valid is False
        assert "build_result" in result.error
        assert "return" in result.error.lower()

    def test_should_return_invalid_when_overlapping_io_names(self):
        """Should detect overlapping input/output names."""
        code = """
class OverlapComponent(Component):
    display_name = "Overlap"

    inputs = [
        StrInput(name="data", display_name="Data"),
    ]
    outputs = [
        Output(name="data", display_name="Data", method="build_data"),
    ]

    def build_data(self):
        return self.data
"""
        result = validate_component_code(code)

        assert result.is_valid is False
        assert "data" in result.error.lower()

    def test_should_return_invalid_when_no_class_name(self):
        """Should return is_valid=False when class name cannot be extracted."""
        with patch(f"{MODULE}._safe_extract_class_name", return_value=None):
            result = validate_component_code("x = 1")

            assert result.is_valid is False
            assert result.class_name is None
            assert "Could not extract class name" in result.error

    def test_should_preserve_code_in_result(self):
        """Result should contain the original code."""
        code = "class Comp(Component):\n    pass"
        result = validate_component_code(code)
        assert result.code == code

    def test_should_handle_component_with_no_outputs(self):
        """Should return valid for component with inputs but no outputs."""
        code = """
class InputOnlyComponent(Component):
    display_name = "InputOnly"

    inputs = [
        StrInput(name="query", display_name="Query"),
    ]
    outputs = []

    def run(self):
        pass
"""
        result = validate_component_code(code)
        assert result.is_valid is True


class TestValidateComponentRuntimeExecution:
    r"""Runtime execution validation catches pydantic-schema bugs static passes cannot detect.

    Bug report: the Assistant generated a Web Scraper component whose
    ``build_articles`` output method constructed ``Data(data=[...])`` with a list
    instead of a dict. Static + template validation passed; the bug only
    surfaced when the user later ran the flow and pydantic raised
    ``ValidationError: data\n  Input should be a valid dictionary``. Runtime
    validation must execute the output methods and surface these pydantic-schema
    failures so the retry loop can recover before the component is handed to the
    user.
    """

    @pytest.mark.asyncio
    async def test_runtime_validation_applies_standalone_model_provider_gate(self, monkeypatch):
        from lfx.base.models.model import LCModelComponent
        from lfx.io import Output
        from lfx.services.model_provider_policy import (
            ModelProviderPolicyContext,
            ModelProviderPolicySnapshot,
        )

        output_called = False

        class DeniedModelComponent(LCModelComponent):
            display_name = "OpenAI"
            outputs = [Output(name="model", display_name="Model", method="build_model")]

            def build_model(self):
                nonlocal output_called
                output_called = True
                return "must-not-run"

        def deny(*, user_id, providers, purpose, attributes=None):
            return ModelProviderPolicySnapshot(
                context=ModelProviderPolicyContext(user_id=user_id, attributes=attributes or {}),
                purpose=purpose,
                candidate_provider_ids=frozenset(providers),
                allowed_provider_ids=frozenset(),
            )

        monkeypatch.setattr("lfx.services.model_provider_policy.utils.resolve_model_provider_policy", deny)
        component = DeniedModelComponent(_user_id="user-1")

        assert await _execute_output_methods_for_validation(component) is None
        assert output_called is False

    @pytest.mark.asyncio
    async def test_should_return_error_when_output_method_builds_data_with_list_payload(self):
        """Bug: Data(data=[list]) slips through runtime validation.

        Exercises the EXACT error path from the bug report: an output method
        that constructs ``Data(data=[{"title": ...}])`` — which pydantic rejects
        because ``Data.data`` must be a dict. The test asserts that
        validate_component_runtime surfaces the pydantic ValidationError
        instead of returning None.
        """
        buggy_code = dedent(
            """
            from lfx.custom import Component
            from lfx.schema.data import Data
            from lfx.template.field.base import Output


            class DummyScraper(Component):
                display_name = "Dummy Scraper"
                description = "Returns dummy articles"

                inputs = []
                outputs = [
                    Output(display_name="Articles", name="articles", method="build_articles"),
                ]

                def build_articles(self) -> Data:
                    return Data(data=[{"title": "Dummy Article", "content": "Placeholder."}])
            """
        ).strip()

        error = await validate_component_runtime(buggy_code)

        assert error is not None, (
            "validate_component_runtime should surface Data(data=[list]) pydantic "
            "errors instead of silently returning None"
        )
        lowered = error.lower()
        assert "valid" in lowered, f"Expected a pydantic validation error message, got: {error!r}"
        assert "dict" in lowered, f"Expected the pydantic message to mention 'dict', got: {error!r}"

    @pytest.mark.asyncio
    async def test_should_return_error_when_output_method_builds_message_with_wrong_type(self):
        """Fix must extend beyond Data to any pydantic model the method builds.

        Exercises the same class of bug against ``Message``: the method passes
        a list to ``text`` (which pydantic coerces to str but validates on
        field-shape). Using ``sender`` with a non-string dict triggers
        ValidationError too.
        """
        buggy_code = dedent(
            """
            from lfx.custom import Component
            from lfx.schema.message import Message
            from lfx.template.field.base import Output


            class DummyMessageComponent(Component):
                display_name = "Dummy Message"
                description = "Builds a broken Message"

                inputs = []
                outputs = [
                    Output(display_name="Out", name="out", method="build_message"),
                ]

                def build_message(self) -> Message:
                    return Message(text="ok", sender={"not": "a string"})
            """
        ).strip()

        error = await validate_component_runtime(buggy_code)

        assert error is not None, (
            "validate_component_runtime should surface pydantic errors for Message, not only for Data"
        )

    @pytest.mark.asyncio
    async def test_should_return_none_when_output_method_builds_valid_data(self):
        """Baseline: a correctly built Data object must not produce an error.

        Guards against the fix becoming too aggressive and rejecting valid
        components (e.g. marking every execution failure as a bug).
        """
        good_code = dedent(
            """
            from lfx.custom import Component
            from lfx.schema.data import Data
            from lfx.template.field.base import Output


            class GoodScraper(Component):
                display_name = "Good Scraper"
                description = "Returns a valid Data object"

                inputs = []
                outputs = [
                    Output(display_name="Articles", name="articles", method="build_articles"),
                ]

                def build_articles(self) -> Data:
                    return Data(data={"title": "Dummy Article", "content": "Placeholder."})
            """
        ).strip()

        error = await validate_component_runtime(good_code)

        assert error is None, f"Expected None for a valid component, got: {error!r}"

    @pytest.mark.asyncio
    async def test_should_reject_component_whose_output_returns_non_dict_built_from_input(self):
        """WS-4 / RC-4 — screenshot 4 bug.

        The component declares a REQUIRED input and its output method builds
        ``Data(data=<str derived from that input>)``. With empty sandbox
        attributes the method raised AttributeError (input missing) and the
        broken Data construction was never reached, so runtime validation
        returned None (false PASS) and the component blew up at flow-build
        time with "JSON data input should be a valid dictionary". Validation
        must exercise output methods with representative inputs and surface
        the pydantic error.
        """
        buggy_code = dedent(
            """
            from lfx.custom import Component
            from lfx.io import MessageTextInput, Output
            from lfx.schema.data import Data


            class AnimalOnomatopoeia(Component):
                display_name = "Animal Onomatopoeia"
                description = "Generates an animal sound"

                inputs = [MessageTextInput(name="animal_name", display_name="Animal Name", required=True)]
                outputs = [Output(display_name="Sound", name="sound", method="make")]

                def make(self) -> Data:
                    return Data(data=self.animal_name[:3])
            """
        ).strip()

        error = await validate_component_runtime(buggy_code)

        assert error is not None, (
            "validate_component_runtime must reject a component whose output builds "
            "Data(data=<str>) from a required input (screenshot 4 regression)"
        )

    @pytest.mark.asyncio
    async def test_should_accept_valid_component_that_consumes_an_input(self):
        """Regression: a component WITH an input that builds a valid Data dict must still pass.

        Guards the WS-4 fix from becoming over-aggressive once output methods
        are exercised with synthesized inputs.
        """
        good_code = dedent(
            """
            from lfx.custom import Component
            from lfx.io import MessageTextInput, Output
            from lfx.schema.data import Data


            class AnimalEcho(Component):
                display_name = "Animal Echo"
                description = "Echoes the animal name in a Data dict"

                inputs = [MessageTextInput(name="animal_name", display_name="Animal Name", required=True)]
                outputs = [Output(display_name="Out", name="out", method="make")]

                def make(self) -> Data:
                    return Data(data={"animal": self.animal_name})
            """
        ).strip()

        error = await validate_component_runtime(good_code)

        assert error is None, f"Valid input-consuming component must pass, got: {error!r}"

    @pytest.mark.asyncio
    async def test_should_accept_valid_component_with_dict_input(self):
        """Review regression guard: the probe must not falsely reject a valid dict-input component.

        A component that forwards a ``DictInput`` straight into
        ``Data(data=self.config)`` is valid; an over-eager probe that set
        ``config="validation_probe"`` made pydantic reject it.
        """
        good_code = dedent(
            """
            from lfx.custom import Component
            from lfx.io import DictInput, Output
            from lfx.schema.data import Data


            class ConfigEcho(Component):
                display_name = "Config Echo"
                description = "Echoes a dict input into Data"

                inputs = [DictInput(name="config", display_name="Config")]
                outputs = [Output(name="out", display_name="Out", method="run")]

                def run(self) -> Data:
                    return Data(data=self.config)
            """
        ).strip()

        error = await validate_component_runtime(good_code)

        assert error is None, f"Valid dict-input component must pass, got: {error!r}"
