"""MariTalk builds a real ChatMaritalk with a scalar model name, including from flows saved with a list."""

from __future__ import annotations

import pytest
from langchain_community.chat_models import ChatMaritalk
from lfx_bundles.maritalk.maritalk import MaritalkModelComponent


def test_should_build_model_with_default_model_name():
    model = MaritalkModelComponent(api_key="k").build_model()

    assert isinstance(model, ChatMaritalk)
    assert model.model == "sabia-2-small"


def test_should_declare_a_scalar_default_model_name():
    model_input = next(i for i in MaritalkModelComponent().inputs if i.name == "model_name")

    assert model_input.value == "sabia-2-small"


@pytest.mark.parametrize(
    ("saved", "expected"), [(["sabia-2-medium"], "sabia-2-medium"), ("sabia-2-medium", "sabia-2-medium")]
)
def test_should_use_saved_model_name_when_flow_saved_a_list_or_a_string(saved, expected):
    model = MaritalkModelComponent(api_key="k", model_name=saved).build_model()

    assert model.model == expected


@pytest.mark.parametrize("saved", [[], ""])
def test_should_raise_when_saved_model_name_is_empty(saved):
    component = MaritalkModelComponent(api_key="k", model_name=saved)

    with pytest.raises(ValueError, match="Select a MariTalk model name"):
        component.build_model()
