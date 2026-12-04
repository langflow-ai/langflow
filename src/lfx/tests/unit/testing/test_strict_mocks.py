"""Tests for the strict-mock guard (lfx.testing.strict_mocks) and its signature checks."""

from __future__ import annotations

import sys
import textwrap
import types
from pathlib import Path
from unittest import mock

import pytest
from lfx.testing import call_signatures, strict_mocks
from lfx.testing.call_signatures import build_call_checker, find_rejected_kwargs, is_third_party
from lfx.testing.strict_mocks import is_guarded_test, record_violations
from pydantic import ValidationError

pytest_plugins = ["pytester"]

_FAKELIB_SOURCE = """
from pydantic import AliasChoices, AliasPath, BaseModel, ConfigDict, Field, model_validator


def graph_store(embedding, *, table_name=""):
    return embedding


class Client:
    def __init__(self, base_url):
        self.base_url = base_url

    def get(self, url, *, timeout=None):
        return url

    @staticmethod
    def make(base_url):
        return Client(base_url)

    @classmethod
    def from_url(cls, base_url):
        return cls(base_url)


class SubClient(Client):
    pass


class ChatModel(BaseModel):
    model: str = ""
    base_url: str | None = None


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = ""


class AliasedModel(BaseModel):
    api_key: str = Field(default="", alias="openai_api_key")
    org: str = Field(default="", validation_alias=AliasChoices("organization", AliasPath("org_info", 0)))
    region: str = Field(default="", validation_alias="location")


class PopulateByNameModel(AliasedModel):
    model_config = ConfigDict(populate_by_name=True)


class ValidateByNameModel(AliasedModel):
    model_config = ConfigDict(validate_by_name=True)


class RemapByValidatorModel(AliasedModel):
    @model_validator(mode="before")
    @classmethod
    def map_field_names(cls, values):
        return {"openai_api_key": values.pop("api_key", ""), **values}


class PassThroughModel(BaseModel):
    model: str = ""
    model_kwargs: dict = {}

    @model_validator(mode="before")
    @classmethod
    def build_extra(cls, values):
        extra = {k: values.pop(k) for k in list(values) if k not in cls.model_fields}
        return {**values, "model_kwargs": {**values.get("model_kwargs", {}), **extra}}


class ModelKwargsValidatorModel(BaseModel):
    model_path: str = ""
    model_kwargs: dict = {}

    @model_validator(mode="before")
    @classmethod
    def build_model_kwargs(cls, values):
        extra = {k: values.pop(k) for k in list(values) if k not in cls.model_fields}
        return {**values, "model_kwargs": extra}


class KwargsInitModel(BaseModel):
    server_url: str = ""
    model_kwargs: dict = {}

    def __init__(self, server_url="", **model_kwargs):
        super().__init__(server_url=server_url, model_kwargs=model_kwargs)


class ForwardingInitModel(BaseModel):
    model: str = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


class ForwardingBase(BaseModel):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


class ForwardedChatModel(ForwardingBase):
    model: str = ""


class ForbidKwargsInitModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server_url: str = ""

    def __init__(self, server_url="", **kwargs):
        super().__init__(server_url=server_url, **kwargs)


def _deprecation_style_init(init):
    def wrapper(self, /, **data):
        init(self, **data)

    return wrapper


class WrappedInitModel(BaseModel):
    model: str = ""


WrappedInitModel.__init__ = _deprecation_style_init(BaseModel.__init__)


class ForbidRoutedModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = ""
    model_kwargs: dict = {}

    @model_validator(mode="before")
    @classmethod
    def build_extra(cls, values):
        extra = {k: values.pop(k) for k in list(values) if k not in cls.model_fields}
        return {**values, "model_kwargs": extra}


class DropsExtrasModel(BaseModel):
    model: str = ""
    model_kwargs: dict = {}


class PositionalInitModel(BaseModel):
    model: str = ""

    def __init__(self, model, **data):
        super().__init__(model=model, **data)


class AllowModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class RequiredModel(BaseModel):
    model: str
    base_url: str = ""
    tags: list = Field(default_factory=list)


class RequiredAliasModel(BaseModel):
    api_key: str = Field(alias="openai_api_key")
    region: str = Field(validation_alias=AliasChoices("location", "zone"))


class FilledByValidatorModel(BaseModel):
    model: str

    @model_validator(mode="before")
    @classmethod
    def default_model(cls, values):
        return {"model": "default", **values}
"""


@pytest.fixture
def fakelib(monkeypatch):
    """A module whose callables count as third-party (its root is not Langflow, tests or stdlib)."""
    module = types.ModuleType("strict_mock_fakelib")
    exec(textwrap.dedent(_FAKELIB_SOURCE), module.__dict__)  # noqa: S102
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


@pytest.fixture(autouse=True)
def _guard_installed():
    strict_mocks.install()


def test_should_flag_renamed_kwarg_when_function_mock_has_no_spec(fakelib):
    with record_violations() as violations, mock.patch("strict_mock_fakelib.graph_store") as graph_store:
        fakelib.graph_store("emb", node_table="nodes")

    assert graph_store.call_count == 1
    assert len(violations) == 1
    violation = violations[0]
    assert violation.target == "strict_mock_fakelib.graph_store"
    assert "node_table" in violation.problem
    assert violation.call_site.startswith(f"{__file__}:")


def test_should_flag_cassandra_graph_node_table_kwarg_against_the_real_class():
    store_module = pytest.importorskip("langchain_community.graph_vectorstores")
    with record_violations() as violations, mock.patch.object(store_module, "CassandraGraphVectorStore") as store:
        store_module.CassandraGraphVectorStore(embedding=object(), node_table="graph")

    assert store.call_count == 1
    assert [v.target for v in violations] == ["langchain_community.graph_vectorstores.CassandraGraphVectorStore"]
    assert "node_table" in violations[0].problem


def test_should_accept_valid_calls_when_function_mock_has_no_spec(fakelib):
    with record_violations() as violations, mock.patch("strict_mock_fakelib.graph_store"):
        fakelib.graph_store("emb", table_name="nodes")

    assert violations == []


def test_should_not_wrap_returned_instance_when_class_is_mocked(fakelib):
    with record_violations() as violations, mock.patch("strict_mock_fakelib.Client") as client_cls:
        client = fakelib.Client("http://x")
        client.anything(bogus=1)

    assert client is client_cls.return_value
    assert violations == []


def test_should_flag_kwargs_a_pydantic_model_silently_drops(fakelib):
    with record_violations() as violations, mock.patch.object(fakelib, "ChatModel"):
        fakelib.ChatModel(model="llama3", base_url="http://x", system="be brief", timeout=5)

    assert len(violations) == 1
    assert "silently drops unknown kwargs ['system', 'timeout']" in violations[0].problem


def test_should_flag_dropped_chat_ollama_kwargs_against_the_real_class():
    ollama = pytest.importorskip("langchain_ollama")
    with record_violations() as violations, mock.patch.object(ollama, "ChatOllama"):
        ollama.ChatOllama(model="llama3", system="be brief", template="{x}", timeout=5)

    assert len(violations) == 1
    assert "['system', 'template', 'timeout']" in violations[0].problem


def test_should_report_rejection_when_pydantic_model_forbids_extra(fakelib):
    with record_violations() as violations, mock.patch.object(fakelib, "StrictModel"):
        fakelib.StrictModel(model="m", other=1)

    assert "(extra='forbid') rejects unknown kwargs ['other']" in violations[0].problem


def test_should_accept_every_alias_kind(fakelib):
    with record_violations() as violations, mock.patch.object(fakelib, "AliasedModel"):
        fakelib.AliasedModel(openai_api_key="k", organization="o", location="eu")
        fakelib.AliasedModel(org_info=["o"])

    assert violations == []


def test_should_flag_field_names_of_aliased_fields_when_model_lacks_populate_by_name(fakelib):
    assert fakelib.AliasedModel(api_key="k").api_key == ""  # the real model drops it

    with record_violations() as violations, mock.patch.object(fakelib, "AliasedModel"):
        fakelib.AliasedModel(api_key="k", org="o", region="eu")

    assert len(violations) == 1
    assert "silently drops unknown kwargs ['api_key', 'org', 'region']" in violations[0].problem


@pytest.mark.parametrize("model_name", ["PopulateByNameModel", "ValidateByNameModel", "RemapByValidatorModel"])
def test_should_accept_field_names_and_aliases_when_model_validates_by_name(fakelib, model_name):
    assert getattr(fakelib, model_name)(api_key="k").api_key == "k"  # the real model keeps it

    with record_violations() as violations, mock.patch.object(fakelib, model_name):
        getattr(fakelib, model_name)(api_key="k", org="o", region="eu")
        getattr(fakelib, model_name)(openai_api_key="k", organization="o", location="eu")

    assert violations == []


@pytest.mark.parametrize(
    "model_name", ["PassThroughModel", "ModelKwargsValidatorModel", "KwargsInitModel", "AllowModel"]
)
def test_should_accept_unknown_kwargs_when_model_passes_extras_through(fakelib, model_name):
    if model_name != "AllowModel":
        assert getattr(fakelib, model_name)(top_p=0.5).model_kwargs == {"top_p": 0.5}  # the real model keeps it

    with record_violations() as violations, mock.patch.object(fakelib, model_name):
        getattr(fakelib, model_name)(model="m", top_p=0.5, n=2)

    assert violations == []


def test_should_flag_unknown_kwargs_when_model_kwargs_field_has_no_validator_routing_extras(fakelib):
    assert fakelib.DropsExtrasModel(top_p=0.5).model_kwargs == {}  # the real model drops it

    with record_violations() as violations, mock.patch.object(fakelib, "DropsExtrasModel"):
        fakelib.DropsExtrasModel(model="m", top_p=0.5, n=2)

    assert len(violations) == 1
    assert "silently drops unknown kwargs ['n', 'top_p']" in violations[0].problem


@pytest.mark.parametrize(
    ("model_name", "verb"),
    [("ForbidKwargsInitModel", "rejects"), ("WrappedInitModel", "silently drops")],
)
def test_should_flag_unknown_kwargs_when_custom_init_cannot_keep_them(fakelib, model_name, verb):
    with record_violations() as violations, mock.patch.object(fakelib, model_name):
        getattr(fakelib, model_name)(foo=1)

    assert len(violations) == 1
    assert f"{verb} unknown kwargs ['foo']" in violations[0].problem


def test_should_accept_unknown_kwargs_when_routing_validator_runs_before_forbid(fakelib):
    assert fakelib.ForbidRoutedModel(foo=1).model_kwargs == {"foo": 1}  # the real model keeps it

    with record_violations() as violations, mock.patch.object(fakelib, "ForbidRoutedModel"):
        fakelib.ForbidRoutedModel(foo=1)

    assert violations == []


@pytest.mark.parametrize(
    ("module_name", "model_name"),
    [("langchain_community.embeddings", "OllamaEmbeddings"), ("langchain_google_genai", "GoogleGenerativeAI")],
)
def test_should_flag_unknown_kwargs_to_real_models_that_drop_or_reject_them(module_name, model_name):
    module = pytest.importorskip(module_name)
    with record_violations() as violations, mock.patch.object(module, model_name):
        getattr(module, model_name)(model="m", foo=1)

    assert len(violations) == 1
    assert "unknown kwargs ['foo']" in violations[0].problem


def test_should_flag_unknown_kwargs_when_init_only_forwards_them(fakelib):
    assert not hasattr(fakelib.ForwardingInitModel(top_p=0.5), "top_p")  # the real model drops it

    with record_violations() as violations, mock.patch.object(fakelib, "ForwardingInitModel"):
        fakelib.ForwardingInitModel(model="m", top_p=0.5)

    assert len(violations) == 1
    assert "silently drops unknown kwargs ['top_p']" in violations[0].problem


@pytest.mark.parametrize("model_name", ["LlamaCpp", "Xinference"])
def test_should_accept_extras_kept_by_real_langchain_community_models(model_name):
    llms = pytest.importorskip("langchain_community.llms")
    with record_violations() as violations, mock.patch.object(llms, model_name):
        getattr(llms, model_name)(model_path="x", top_p=0.5, n_threads=2, foo=1)

    assert violations == []


@pytest.mark.parametrize("model_name", ["ChatModel", "ForwardedChatModel"])
def test_should_flag_positional_args_when_pydantic_model_takes_keywords_only(fakelib, model_name):
    with pytest.raises(TypeError):
        getattr(fakelib, model_name)("llama3")  # the real model rejects it

    with record_violations() as violations, mock.patch.object(fakelib, model_name):
        getattr(fakelib, model_name)("llama3")
        getattr(fakelib, model_name)(model="llama3")

    assert len(violations) == 1
    assert f"pydantic model {model_name} takes no positional arguments, got 1" in violations[0].problem


def test_should_flag_positional_args_to_the_real_chat_ollama():
    ollama = pytest.importorskip("langchain_ollama")
    with pytest.raises(TypeError):
        ollama.ChatOllama("llama3")  # the real model rejects it

    with record_violations() as violations, mock.patch.object(ollama, "ChatOllama"):
        ollama.ChatOllama("llama3")

    assert len(violations) == 1
    assert "takes no positional arguments" in violations[0].problem


def test_should_accept_positional_args_a_custom_model_init_declares(fakelib):
    assert fakelib.PositionalInitModel("llama3").model == "llama3"

    with record_violations() as violations, mock.patch.object(fakelib, "PositionalInitModel"):
        fakelib.PositionalInitModel("llama3")
        fakelib.PositionalInitModel("llama3", "extra")

    assert len(violations) == 1
    assert "too many positional arguments" in violations[0].problem


def test_should_drop_self_when_instance_method_is_patched_on_the_class(fakelib):
    with record_violations() as violations, mock.patch("strict_mock_fakelib.Client.get"):
        client = fakelib.Client("http://x")
        client.get("/path", timeout=3)
        client.get("/path", retries=2)

    assert len(violations) == 1
    assert "retries" in violations[0].problem
    assert violations[0].target == "strict_mock_fakelib.Client.get"


@pytest.mark.parametrize("owner_name", ["Client", "SubClient"])
@pytest.mark.parametrize("method_name", ["make", "from_url"])
def test_should_keep_first_parameter_for_static_and_class_methods(fakelib, owner_name, method_name):
    owner = getattr(fakelib, owner_name)
    with record_violations() as violations, mock.patch.object(owner, method_name):
        getattr(owner, method_name)("http://x")
        getattr(owner, method_name)("http://x", "extra")

    assert len(violations) == 1
    assert "too many positional arguments" in violations[0].problem


def test_should_check_inherited_instance_method_patched_on_subclass(fakelib):
    with record_violations() as violations, mock.patch.object(fakelib.SubClient, "get"):
        fakelib.SubClient("http://x").get("/path", retries=2)

    assert len(violations) == 1


def test_should_check_async_mock_from_new_callable(fakelib):
    with record_violations() as violations, mock.patch.object(fakelib, "graph_store", new_callable=mock.AsyncMock):
        coroutine = fakelib.graph_store("emb", node_table="nodes")
        coroutine.close()

    assert len(violations) == 1


@pytest.mark.parametrize(
    "patch_kwargs",
    [{"autospec": True}, {"spec": True}, {"new": mock.MagicMock(spec=lambda _embedding: None)}],
    ids=["autospec", "spec", "specced-new"],
)
def test_should_leave_specced_mocks_untouched(fakelib, patch_kwargs):
    # Only autospec enforces the signature itself; spec= mocks are the test author's explicit choice.
    with record_violations() as violations, mock.patch.object(fakelib, "graph_store", **patch_kwargs):
        try:
            fakelib.graph_store("emb", node_table="nodes")
        except TypeError:
            assert "autospec" in patch_kwargs

    assert violations == []


def test_should_check_unspecced_mock_installed_with_monkeypatch_object_form(fakelib, monkeypatch):
    with record_violations() as violations:
        monkeypatch.setattr(fakelib, "graph_store", mock.MagicMock())
        fakelib.graph_store("emb", node_table="nodes")

    assert len(violations) == 1


def test_should_check_unspecced_mock_installed_with_monkeypatch_string_form(fakelib, monkeypatch):
    with record_violations() as violations:
        monkeypatch.setattr("strict_mock_fakelib.Client.get", mock.MagicMock())
        fakelib.Client("http://x").get("/path", retries=2)

    assert len(violations) == 1


@pytest.mark.parametrize("owner_name", ["Client", "SubClient"])
@pytest.mark.parametrize("method_name", ["make", "from_url"])
def test_should_check_static_and_class_methods_replaced_with_monkeypatch(fakelib, monkeypatch, owner_name, method_name):
    owner = getattr(fakelib, owner_name)
    with record_violations() as violations:
        monkeypatch.setattr(owner, method_name, mock.MagicMock())
        getattr(owner, method_name)("http://x")
        getattr(owner, method_name)(url="http://x")

    assert len(violations) == 1
    assert "url" in violations[0].problem
    assert violations[0].target == f"strict_mock_fakelib.{owner_name}.{method_name}"


def test_should_flag_required_field_the_call_omits(fakelib):
    with pytest.raises(ValidationError):
        fakelib.RequiredModel(base_url="http://x")  # the real model rejects it

    with record_violations() as violations, mock.patch.object(fakelib, "RequiredModel"):
        fakelib.RequiredModel(base_url="http://x")
        fakelib.RequiredModel(model="m")

    assert len(violations) == 1
    assert "pydantic model RequiredModel requires fields the call omits ['model']" in violations[0].problem


def test_should_accept_required_fields_set_by_alias_or_validation_alias(fakelib):
    assert fakelib.RequiredAliasModel(openai_api_key="k", zone="z").region == "z"

    with record_violations() as violations, mock.patch.object(fakelib, "RequiredAliasModel"):
        fakelib.RequiredAliasModel(openai_api_key="k", zone="z")
        fakelib.RequiredAliasModel(location="l")

    assert len(violations) == 1
    assert "omits ['api_key']" in violations[0].problem


def test_should_accept_required_field_a_before_validator_fills(fakelib):
    assert fakelib.FilledByValidatorModel().model == "default"

    with record_violations() as violations, mock.patch.object(fakelib, "FilledByValidatorModel"):
        fakelib.FilledByValidatorModel()

    assert violations == []


def test_should_flag_required_argument_a_custom_model_init_declares(fakelib):
    with pytest.raises(TypeError):
        fakelib.PositionalInitModel()  # the real model rejects it

    with record_violations() as violations, mock.patch.object(fakelib, "PositionalInitModel"):
        fakelib.PositionalInitModel()
        fakelib.PositionalInitModel(model="m")

    assert len(violations) == 1
    assert "missing a required argument: 'model'" in violations[0].problem


def test_should_flag_required_field_omitted_from_a_real_langchain_model():
    fake_chat_models = pytest.importorskip("langchain_core.language_models.fake_chat_models")
    with pytest.raises(ValidationError):
        fake_chat_models.FakeListChatModel()  # the real model rejects it

    with record_violations() as violations, mock.patch.object(fake_chat_models, "FakeListChatModel"):
        fake_chat_models.FakeListChatModel()
        fake_chat_models.FakeListChatModel(responses=["ok"])

    assert len(violations) == 1
    assert "requires fields the call omits ['responses']" in violations[0].problem


def test_should_ignore_monkeypatch_with_a_plain_function(fakelib, monkeypatch):
    with record_violations() as violations:
        monkeypatch.setattr(fakelib, "graph_store", lambda *_a, **_k: None)
        fakelib.graph_store("emb", node_table="nodes")

    assert violations == []


@pytest.mark.parametrize("target", ["lfx.testing.call_signatures.is_third_party", "os.getcwd"])
def test_should_ignore_first_party_and_stdlib_originals(target):
    module_name, attribute = target.rsplit(".", 1)
    with record_violations() as violations, mock.patch(target):
        getattr(sys.modules[module_name], attribute)("unexpected", bogus=1)

    assert violations == []


def test_should_ignore_attributes_created_by_the_patch(fakelib):
    with record_violations() as violations, mock.patch.object(fakelib, "brand_new", create=True):
        fakelib.brand_new(anything=1)

    assert violations == []


def test_should_check_mock_patched_outside_a_guarded_block_when_called_inside_one(fakelib):
    with mock.patch("strict_mock_fakelib.graph_store") as graph_store:
        fakelib.graph_store("emb", node_table="nodes")  # no active block: nothing to record into

        with record_violations() as violations:
            fakelib.graph_store("emb", node_table="nodes")

    assert graph_store.call_count == 2
    assert len(violations) == 1
    assert "node_table" in violations[0].problem


def test_should_not_run_the_checker_when_no_block_is_active(fakelib):
    with (
        mock.patch("strict_mock_fakelib.graph_store"),
        mock.patch(
            "lfx.testing.call_signatures._describe_bind_failure", wraps=call_signatures._describe_bind_failure
        ) as describe,
    ):
        fakelib.graph_store("emb", node_table="nodes")
        describe.assert_not_called()

        with record_violations():
            fakelib.graph_store("emb", node_table="nodes")
        describe.assert_called_once()


def test_should_keep_recording_into_outer_block_when_empty_inner_block_exits(fakelib):
    with record_violations() as outer, mock.patch("strict_mock_fakelib.graph_store"):
        with record_violations() as inner:
            pass
        fakelib.graph_store("emb", node_table="nodes")

    assert inner == []
    assert len(outer) == 1
    assert "node_table" in outer[0].problem


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/backend/tests/unit/components/vectorstores/test_x.py", True),
        ("src/lfx/tests/unit/components/test_x.py", True),
        ("src/bundles/slack/tests/test_x.py", True),
        ("src/bundles/lfx-bundles/tests/notion/test_x.py", True),
        ("src/backend/tests/unit/api/test_x.py", False),
        ("src/lfx/tests/unit/testing/test_x.py", False),
        ("src/bundles/slack/src/lfx_slack/component.py", False),
        ("tests", False),
    ],
)
def test_is_guarded_test_should_match_component_and_bundle_tests_only(path, expected):
    assert is_guarded_test(Path(path)) is expected


@pytest.mark.parametrize(
    ("module", "expected"),
    [
        ("langchain_ollama.chat_models", True),
        ("lfx.components.x", False),
        ("langflow.api", False),
        ("lfx_slack.component", False),
        ("_lfx_ext.official.slack", False),
        ("tests.unit.x", False),
        ("json.decoder", False),
        ("", False),
        (None, False),
    ],
)
def test_is_third_party_should_classify_by_module_root(module, expected):
    def func():
        return None

    func.__module__ = module
    assert is_third_party(func) is expected


def test_should_skip_callables_without_an_inspectable_signature():
    class Opaque:
        __signature__ = "not a signature"

        def __call__(self):
            return None

    assert build_call_checker(Opaque(), drop_first=False) is None
    assert find_rejected_kwargs(Opaque(), ["x"]) == []


def test_find_rejected_kwargs_should_accept_anything_when_function_takes_var_kwargs():
    def takes_kwargs(a, **kwargs):
        return a, kwargs

    def takes_named(a, *, b):
        return a, b

    assert find_rejected_kwargs(takes_kwargs, ["x", "y"]) == []
    assert find_rejected_kwargs(takes_named, ["a", "b", "c"]) == ["c"]


_GUARDED_TEST_FILE = """
import sys
import types
from unittest import mock

fakelib = types.ModuleType("strict_mock_e2e_lib")
exec("def connect(host, *, table_name=''):\\n    return host", fakelib.__dict__)
sys.modules["strict_mock_e2e_lib"] = fakelib


def test_swallowed_bad_call():
    with mock.patch("strict_mock_e2e_lib.connect"):
        try:
            fakelib.connect("h", node_table="t")
        except Exception:
            pass
"""


_TEARDOWN_TEST_FILE = """
import sys
import types
from unittest import mock

import pytest

fakelib = types.ModuleType("strict_mock_teardown_lib")
exec("def connect(host, *, table_name=''):\\n    return host", fakelib.__dict__)
sys.modules["strict_mock_teardown_lib"] = fakelib


@pytest.fixture
def connection():
    with mock.patch("strict_mock_teardown_lib.connect"):
        yield
        fakelib.connect("h", node_table="teardown")


def test_bad_call_in_fixture_teardown(connection):
    pass


def test_bad_call_in_test_body_reported_once(connection):
    fakelib.connect("h", node_table="body")
"""


def test_plugin_should_report_teardown_violations_once_and_call_violations_in_the_call_phase(pytester):
    test_file = pytester.path / "tests/unit/components" / "test_guard_teardown.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text(_TEARDOWN_TEST_FILE)

    result = pytester.runpytest_subprocess(
        "-p", "lfx.testing.strict_mocks", "-p", "no:cacheprovider", "-rN", str(test_file)
    )

    # Each test errors in teardown for its fixture's bad call; the body call fails the call phase only.
    result.assert_outcomes(passed=1, failed=1, errors=2)
    violation_lines = [line for line in result.outlines if "strict_mock_teardown_lib.connect called at" in line]
    assert sum("test_guard_teardown.py:17" in line for line in violation_lines) == 2
    assert sum("test_guard_teardown.py:25" in line for line in violation_lines) == 1
    assert len(violation_lines) == 3


@pytest.mark.parametrize(
    ("subdir", "outcome"),
    [("tests/unit/components", {"failed": 1}), ("tests/unit/api", {"passed": 1})],
    ids=["guarded", "unguarded"],
)
def test_plugin_should_fail_only_guarded_tests_with_target_args_and_call_site(pytester, subdir, outcome):
    test_file = pytester.path / subdir / "test_guard_e2e.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text(_GUARDED_TEST_FILE)

    # A subprocess: an in-process run would uninstall the guard from this session on exit.
    result = pytester.runpytest_subprocess("-p", "lfx.testing.strict_mocks", "-p", "no:cacheprovider", str(test_file))

    result.assert_outcomes(**outcome)
    if outcome.get("failed"):
        result.stdout.fnmatch_lines(
            [
                "*Strict-mock guard*",
                "*strict_mock_e2e_lib.connect called at *test_guard_e2e.py:14*node_table*",
            ]
        )


_SESSION_FIXTURE_CONFTEST = """
import sys
import types
from unittest import mock

import pytest

fakelib = types.ModuleType("strict_mock_session_lib")
exec("def connect(host, *, table_name=''):\\n    return host", fakelib.__dict__)
sys.modules["strict_mock_session_lib"] = fakelib


@pytest.fixture(scope="session")
def connect_mock():
    with mock.patch("strict_mock_session_lib.connect") as connect:
        yield connect
"""


def test_plugin_should_check_session_mock_first_entered_by_an_unguarded_test(pytester):
    pytester.makeconftest(_SESSION_FIXTURE_CONFTEST)
    api_test = pytester.path / "tests/unit/api/test_a_api.py"
    component_test = pytester.path / "tests/unit/components/test_b_component.py"
    for path in (api_test, component_test):
        path.parent.mkdir(parents=True)
    api_test.write_text("def test_api(connect_mock):\n    connect_mock('h', node_table='api')\n")
    component_test.write_text(
        "import strict_mock_session_lib\n\n\n"
        "def test_component(connect_mock):\n    strict_mock_session_lib.connect('h', node_table='component')\n"
    )

    result = pytester.runpytest_subprocess(
        "-p", "lfx.testing.strict_mocks", "-p", "no:cacheprovider", str(api_test), str(component_test)
    )

    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*strict_mock_session_lib.connect called at *test_b_component.py:5*node_table*"])
