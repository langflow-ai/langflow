"""find_rejected_kwargs reports the keywords a provider class rejects or silently drops."""

from __future__ import annotations

from typing import Any

from lfx.testing.call_signatures import find_rejected_kwargs
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator


class _Forbid(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = ""


class _Allow(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: str = ""


class _Ignore(BaseModel):
    model: str = ""


class _RoutesExtras(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = ""
    model_kwargs: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def build_extra(cls, values: dict[str, Any]) -> dict[str, Any]:
        extras = {k: values.pop(k) for k in list(values) if k not in cls.model_fields}
        return {**values, "model_kwargs": extras}


class _AfterValidatorNamedLikeRouter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = ""

    @model_validator(mode="after")
    def build_extra(self) -> _AfterValidatorNamedLikeRouter:
        return self


class _OwnInitKeepsKwargs(BaseModel):
    model: str = ""

    def __init__(self, server_url: str = "", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._server_url = server_url


class _PureForwarder(BaseModel):
    model: str = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)


class _Aliased(BaseModel):
    count: int = Field(default=0, alias="out", validation_alias="incoming")
    size: int = Field(default=0, alias="width")
    mode: str = Field(default="", validation_alias=AliasChoices("kind", "flavor"))


class _AliasedByName(_Aliased):
    model_config = ConfigDict(populate_by_name=True)


def test_should_reject_unknown_kwarg_when_model_forbids_extras():
    assert find_rejected_kwargs(_Forbid, ["model", "temperature"]) == ["temperature"]


def test_should_report_dropped_kwarg_when_model_ignores_extras():
    assert find_rejected_kwargs(_Ignore, ["model", "temperature"]) == ["temperature"]


def test_should_pass_unknown_kwarg_when_model_allows_extras():
    assert find_rejected_kwargs(_Allow, ["model", "temperature"]) == []


def test_should_pass_unknown_kwarg_when_routing_before_validator_beats_forbid():
    assert _RoutesExtras(temperature=0.5).model_kwargs == {"temperature": 0.5}
    assert find_rejected_kwargs(_RoutesExtras, ["model", "temperature"]) == []


def test_should_reject_unknown_kwarg_when_router_named_validator_runs_after():
    assert find_rejected_kwargs(_AfterValidatorNamedLikeRouter, ["temperature"]) == ["temperature"]


def test_should_pass_unknown_kwarg_when_own_init_takes_kwargs():
    assert find_rejected_kwargs(_OwnInitKeepsKwargs, ["server_url", "temperature"]) == []


def test_should_report_dropped_kwarg_when_init_only_forwards_args_and_kwargs():
    assert find_rejected_kwargs(_PureForwarder, ["model", "temperature"]) == ["temperature"]


def test_should_reject_alias_when_field_also_sets_validation_alias():
    assert _Aliased(out=7).count == 0

    assert find_rejected_kwargs(_Aliased, ["out", "count", "incoming"]) == ["out", "count"]


def test_should_accept_field_name_but_not_alias_when_populate_by_name_and_validation_alias_set():
    assert _AliasedByName(count=7).count == 7

    assert find_rejected_kwargs(_AliasedByName, ["count", "incoming", "out"]) == ["out"]


def test_should_accept_alias_and_every_alias_choice():
    assert find_rejected_kwargs(_Aliased, ["width", "kind", "flavor"]) == []
    assert find_rejected_kwargs(_Aliased, ["size", "mode"]) == ["size", "mode"]


def test_should_reject_unknown_kwarg_when_function_has_no_var_keyword():
    def call(model: str, *, timeout: int = 0) -> None: ...

    assert find_rejected_kwargs(call, ["model", "timeout", "system"]) == ["system"]


def test_should_pass_any_kwarg_when_function_takes_var_keyword():
    def call(model: str, **kwargs: Any) -> None: ...

    assert find_rejected_kwargs(call, ["model", "system"]) == []


def test_should_return_nothing_when_signature_is_unreadable():
    assert find_rejected_kwargs(type, ["anything"]) == []
