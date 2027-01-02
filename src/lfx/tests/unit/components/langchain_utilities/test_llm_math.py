from types import SimpleNamespace

import pytest
from lfx.components.langchain_utilities.llm_math import LLMMathChainComponent
from lfx.utils.python_repl_security import CodeExecutionDisabledError


@pytest.mark.parametrize("policy", [{"allow_custom_components": False}, {"block_code_interpreter_components": True}])
def test_math_chain_checks_policy_before_calling_model(monkeypatch, policy):
    component = LLMMathChainComponent()
    monkeypatch.setattr(
        "lfx.services.deps.get_settings_service",
        lambda: SimpleNamespace(settings=SimpleNamespace(**policy)),
    )
    with pytest.raises(CodeExecutionDisabledError):
        component.invoke_chain()
