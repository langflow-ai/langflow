"""Tests for the static rules behind the component health test.

The classes below are only parsed, never run: each method holds the code pattern a rule must
(or must not) report.
"""

from __future__ import annotations

import pytest
from lfx.io import DropdownInput, MultiselectInput, StrInput
from pydantic import BaseModel

from tests.unit.components.component_health_rules import (
    find_incomplete_models,
    find_label_mismatches,
    find_missing_imports,
    find_rejected_component_kwargs,
    is_missing_dependency,
)

SEARCH_TYPES = ["Traversal", "MMR Traversal"]
SEARCH_ARGS = {"Traversal": "traversal", "MMR traversal": "mmr_traversal"}
PROVIDERS = {"OpenAI": 1, "Anthropic": 2, "Groq": 3}
SEARCH_INPUTS = [DropdownInput(name="search_type", options=SEARCH_TYPES, value="Traversal")]


class MisspelledLabels:
    def compare(self):
        if self.search_type == "MMR traversal":
            return 1
        if "MMR TRAVERSAL" != self.search_type:  # noqa: SIM300 - the reversed operand order is the case under test
            return 2
        return self.search_type in ("Traversal", "mmr Traversal")

    def match(self):
        match self.search_type:
            case "Traversal" | "Similarity":
                return 1
        return 0

    def lookup(self):
        return SEARCH_ARGS[self.search_type]


class CorrectLabels:
    MODES = {"Traversal": 1, "MMR Traversal": 2}

    def compare(self):
        if self.search_type == "MMR Traversal" or self.search_type == "":  # noqa: PLR1714 - two separate compares under test
            return 1
        if self.search_type.lower() == "mmr traversal":
            return 2
        return self.search_type in {"Traversal"}

    def lookup(self):
        return self.MODES[self.search_type] + CorrectLabels.MODES.get(self.search_type, 0)

    def fallthrough(self):
        return PROVIDERS.get(self.provider, "custom")


def test_label_check_should_flag_literals_and_mapping_keys_missing_from_options():
    problems = find_label_mismatches(MisspelledLabels, SEARCH_INPUTS)

    assert len(problems) == 5
    assert all(problem.startswith(f"{__file__}:") for problem in problems)
    joined = "\n".join(problems)
    assert "self.search_type compared with ['MMR traversal'], not in options ['MMR Traversal', 'Traversal']" in joined
    for literal in ("'MMR TRAVERSAL'", "'mmr Traversal'", "'Similarity'"):
        assert literal in joined
    assert "mapping indexed by self.search_type uses keys ['MMR traversal']" in joined


class NonLiteralCases:
    def match(self):
        match self.search_type:
            case -1:
                return -1
            case SEARCH_INPUTS.__class__:
                return 0
            case "Traversal" | "Similarity":
                return 1
        return 2


def test_label_check_should_skip_non_literal_match_values_and_still_flag_string_cases():
    problems = find_label_mismatches(NonLiteralCases, SEARCH_INPUTS)

    assert len(problems) == 1
    assert "self.search_type compared with ['Similarity']" in problems[0]


def test_label_check_should_accept_exact_normalized_empty_and_fallthrough_comparisons():
    inputs = [*SEARCH_INPUTS, DropdownInput(name="provider", options=["OpenAI", "Custom"], value="OpenAI")]

    assert find_label_mismatches(CorrectLabels, inputs) == []


@pytest.mark.parametrize(
    "dynamic_input",
    [
        DropdownInput(name="search_type", options=SEARCH_TYPES, combobox=True),
        DropdownInput(name="search_type", options=SEARCH_TYPES, refresh_button=True),
        DropdownInput(name="search_type", options=[]),
        StrInput(name="search_type"),
    ],
    ids=["combobox", "refresh-button", "no-options", "free-text"],
)
def test_label_check_should_skip_inputs_whose_values_are_not_fixed(dynamic_input):
    assert find_label_mismatches(MisspelledLabels, [dynamic_input]) == []


class Membership:
    def check(self):
        return "Bad" in self.tags or "gpt" in self.model


def test_label_check_should_treat_reverse_membership_as_a_label_only_for_list_inputs():
    inputs = [
        MultiselectInput(name="tags", options=["Good"], value=[]),
        DropdownInput(name="model", options=["gpt-4o"], value="gpt-4o"),
    ]

    problems = find_label_mismatches(Membership, inputs)

    assert len(problems) == 1
    assert "self.tags compared with ['Bad']" in problems[0]


def test_rules_should_return_nothing_when_class_source_is_unavailable():
    generated = type("Generated", (), {})

    assert find_label_mismatches(generated, SEARCH_INPUTS) == []
    assert find_rejected_component_kwargs(generated) == []
    assert find_missing_imports(generated) == []


class GraphStoreKwargs:
    def renamed(self):
        from langchain_community.graph_vectorstores import CassandraGraphVectorStore

        return CassandraGraphVectorStore(embedding=None, node_table="nodes")

    def current(self):
        from langchain_community.graph_vectorstores import CassandraGraphVectorStore

        return CassandraGraphVectorStore(embedding=None, table_name="nodes")

    def through_module(self):
        import langchain_community.graph_vectorstores as stores

        return stores.CassandraGraphVectorStore(embedding=None, node_table="nodes")


def test_kwargs_check_should_flag_the_cassandra_graph_node_table_rename():
    pytest.importorskip("langchain_community.graph_vectorstores")

    problems = find_rejected_component_kwargs(GraphStoreKwargs)

    assert len(problems) == 2
    assert "CassandraGraphVectorStore() does not accept kwargs ['node_table']" in problems[0]
    assert "stores.CassandraGraphVectorStore() does not accept kwargs ['node_table']" in problems[1]


class OllamaKwargs:
    def build(self, extra):
        from langchain_ollama import ChatOllama

        return ChatOllama(model="llama3", system="be brief", **extra)


def test_kwargs_check_should_flag_explicit_kwargs_a_pydantic_model_drops_and_skip_spreads():
    pytest.importorskip("langchain_ollama")

    problems = find_rejected_component_kwargs(OllamaKwargs)

    assert len(problems) == 1
    assert "ChatOllama() does not accept kwargs ['system']" in problems[0]


def local_helper(**kwargs):
    return kwargs


class UncheckedCalls:
    def calls(self, client):
        from lfx.schema.data import Data
        from not_an_installed_package_xyz import Thing

        local_helper(bogus=1)
        self.method(bogus=1)
        client.send(bogus=1)
        Thing(bogus=1)
        return Data(bogus=1)


def test_kwargs_check_should_ignore_local_first_party_and_unresolvable_callables():
    assert find_rejected_component_kwargs(UncheckedCalls) == []


class BrokenImports:
    def removed_name(self):
        from json import NoSuchDecoder

        return NoSuchDecoder

    def removed_submodule(self):
        import json.no_such_module

        return json

    def re_raised(self):
        try:
            from json import AlsoMissing
        except ImportError as exc:
            msg = "install it"
            raise ImportError(msg) from exc
        return AlsoMissing


class GuardedImports:
    def optional_package(self):
        import not_an_installed_package_xyz

        return not_an_installed_package_xyz

    def fallback(self):
        try:
            from json import NoSuchDecoder
        except ImportError:
            return None
        return NoSuchDecoder

    def present(self):
        from json import JSONDecoder

        return JSONDecoder


def test_import_check_should_flag_names_and_modules_an_installed_library_lacks():
    problems = find_missing_imports(BrokenImports)

    assert len(problems) == 3
    assert "cannot import NoSuchDecoder from json" in problems[0]
    assert "cannot import json.no_such_module" in problems[1]
    assert "cannot import AlsoMissing from json" in problems[2]


def test_import_check_should_ignore_absent_packages_fallbacks_and_present_names():
    assert find_missing_imports(GuardedImports) == []


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ModuleNotFoundError("No module named 'not_installed_xyz'", name="not_installed_xyz"), True),
        (ModuleNotFoundError("No module named 'not_installed_xyz.sub'", name="not_installed_xyz.sub"), True),
        (ImportError("Please install the extra"), True),
        (ImportError("cannot import name 'Client' from 'json'", name="json"), False),
        (ModuleNotFoundError("No module named 'json.gone'", name="json.gone"), False),
        (
            ImportError("libxml2.so.2: cannot open shared object file: No such file or directory", name="json"),
            True,
        ),
        (ImportError("dlopen(json.so, 0x0002): Library not loaded: @rpath/libxml2.2.dylib", name="json"), True),
        (ImportError("dlopen(json.so, 2): image not found", name="json"), True),
        (
            ImportError("DLL load failed while importing json: The specified module could not be found.", name="json"),
            True,
        ),
    ],
    ids=[
        "absent-package",
        "absent-parent",
        "custom-message",
        "removed-name",
        "removed-submodule",
        "native-lib-linux",
        "native-lib-macos",
        "native-lib-macos-legacy",
        "native-lib-windows",
    ],
)
def test_is_missing_dependency_should_separate_absent_packages_from_broken_ones(error, expected):
    assert is_missing_dependency(error) is expected


def test_is_missing_dependency_should_treat_namespace_parent_as_absent_distribution():
    pytest.importorskip("google.cloud")
    error = ModuleNotFoundError(
        "No module named 'google.cloud.not_installed_xyz'", name="google.cloud.not_installed_xyz"
    )

    assert is_missing_dependency(error) is True


class ForeignUnfinishedModel(BaseModel):
    value: NotDefinedAnywhere  # noqa: F821  # deliberately unresolved: an incomplete model from another module


PROBE_SOURCE = """
from pydantic import BaseModel

class Finished(BaseModel):
    value: int

class Unfinished(BaseModel):
    value: "Missing"

class Probe:
    class NestedFinished(BaseModel):
        value: int

    class NestedUnfinished(BaseModel):
        value: "Missing"

    def run(self):
        return Finished
"""


def _load_probe(source: str) -> type:
    namespace = {"__name__": "_health_probe", "ForeignUnfinishedModel": ForeignUnfinishedModel}
    exec(source, namespace)  # noqa: S102  # a module-less load, like a component loaded from code
    return namespace["Probe"]


def test_model_check_should_flag_unfinished_models_at_top_level_and_nested_but_not_imported_ones():
    assert not ForeignUnfinishedModel.__pydantic_complete__

    assert find_incomplete_models(_load_probe(PROBE_SOURCE)) == [
        "Probe: pydantic model Probe.NestedUnfinished is not fully defined "
        "when loaded from code and will fail on first validation",
        "Probe: pydantic model Unfinished is not fully defined when loaded from code and will fail on first validation",
    ]


@pytest.mark.parametrize(
    "source",
    [
        "from pydantic import BaseModel\nclass Done(BaseModel):\n    value: int\n"
        "class Probe:\n    def run(self): pass\n",
        "class Probe:\n    pass\n",
    ],
    ids=["complete-models", "no-methods-no-models"],
)
def test_model_check_should_return_nothing_when_source_models_are_complete(source):
    assert find_incomplete_models(_load_probe(source)) == []
