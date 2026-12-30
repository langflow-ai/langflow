import asyncio
import http  # Added for HTTPStatus
import json
import time
from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
from typing import Any, cast

import aiohttp

from lfx.base.models.chat_result import get_chat_result
from lfx.base.models.decisions.policy import Acceptance, accept_top_outcome, validate_probability
from lfx.base.models.decisions.providers import MAX_TIMEOUT
from lfx.base.models.decisions.runtime import decision_token_usage, evaluate_decision, request_variables_of
from lfx.base.models.decisions.schema import DecisionConfigurationError, DecisionEvaluationError, decision_request
from lfx.base.models.model_utils import get_model_name
from lfx.base.models.provider_registry import resolve_provider_id
from lfx.base.models.provider_selection import raw_model_provider_names
from lfx.base.models.unified_models import handle_model_input_update
from lfx.custom.custom_component.component import Component
from lfx.field_typing.range_spec import RangeSpec
from lfx.inputs.inputs import (
    BoolInput,
    DropdownInput,
    FloatInput,
    HandleInput,
    IntInput,
    ModelInput,
    MultilineInput,
)
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.schema.properties import Usage
from lfx.schema.token_usage import accumulate_usage, extract_usage_from_message
from lfx.services.tracing.base import callback_invocation_scope
from lfx.template.field.base import UNDEFINED, Output

_LANGUAGE_MODEL, _DECISION_MODEL = "Language Model", "Decision Model"
_STOP, _USE_FALLBACK = "Stop with error", "Use fallback model"
# The question the decision model answers, from the Optimization preference. Not editable in this release.
_DECISION_QUESTIONS = {
    "quality": "Which model should answer this input? Prefer the highest-quality answer.",
    "speed": "Which model should answer this input? Prefer the fastest answer.",
    "cost": "Which model should answer this input? Prefer the lowest cost.",
    "balanced": "Which model should answer this input? Prefer a balance of quality, speed, and cost.",
}
_REASON_TEXT = {
    "below_minimum_probability": "the decision model wasn't sure enough of any model",
    "tied_top_probability": "the decision model rated two or more models equally likely",
    "refusal": "the decision model declined to choose",
    "evaluation_error": "the decision model failed",
}


class ModelSelectionUncertainError(RuntimeError):
    """The decision model wasn't sure enough of one model, and Selection Failure Action is Stop with error."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class ModelSelectionGenerationError(RuntimeError):
    """The model the selector chose failed to answer. Never retried on another model."""

    def __init__(self, message: str, *, candidate_id: str, selection_source: str) -> None:
        super().__init__(message)
        self.candidate_id = candidate_id
        self.selection_source = selection_source


@dataclass
class _Candidate:
    """One model connected to Language Models, identified by the node that built it."""

    id: str
    model: Any
    base_label: str
    source_name: str | None = None
    provider: str | None = None
    model_name: str | None = None
    policy_names: tuple[str, ...] = ()
    status: str = "eligible"
    status_reason: str | None = None
    label: str = ""
    # The node ID and output that feed Language Models; None without a graph.
    source: tuple[str, str | None] | None = None

    def evidence(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "provider": self.provider,
            "model": self.model_name,
            "status": self.status,
            "status_reason": self.status_reason,
        }


@dataclass(frozen=True)
class _Selection:
    candidate: _Candidate
    source: str  # decision, fallback or only_candidate
    reason: str
    probability: float | None = None


def _text_message(text: str) -> Message:
    return Message(data={"text": text})


def _model_name_of(model: Any) -> str | None:
    name = get_model_name(model, display_name=None) if model is not None else None
    return name.strip() if isinstance(name, str) and name.strip() else None


def _add_usage(*usages: Usage | None) -> Usage | None:
    """Judgment and generation are separate calls, so their tokens add up."""
    present = [usage for usage in usages if usage is not None]
    if not present:
        return None

    def total(field: str) -> int | None:
        counts = [getattr(usage, field) for usage in present if getattr(usage, field) is not None]
        return sum(counts) if counts else None

    return Usage(
        input_tokens=total("input_tokens"), output_tokens=total("output_tokens"), total_tokens=total("total_tokens")
    )


def _policy_identity(
    component: Any, model: Any, settings: Mapping[str, Any] | None = None
) -> tuple[str | None, tuple[str, ...]]:
    """The provider and model names a candidate's node runs, read from its settings, never its secrets.

    A node that never ran hasn't given its component any settings, so pass the node's own as ``settings``.
    """

    def setting(name: str) -> Any:
        return settings[name] if settings is not None and name in settings else getattr(component, name, None)

    names: list[str] = []
    provider: str | None = None
    standalone = getattr(component, "_model_provider_policy_id", None)
    standalone_id = standalone() if callable(standalone) else None
    if standalone_id:
        provider = standalone_id
        names.extend(component._standalone_model_policy_selection(settings)[0])  # noqa: SLF001
    elif isinstance((getattr(component, "_inputs", None) or {}).get("model"), ModelInput):
        selection = setting("model")
        providers = raw_model_provider_names(["model"], {"model": selection, "provider": setting("provider")})
        if providers:
            provider = providers[0]
            override = setting("model_name")
            first = selection[0] if isinstance(selection, list) and selection else selection
            name = override if isinstance(override, str) and override.strip() else None
            if name is None and isinstance(first, Mapping):
                name = first.get("name")
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
    if (runs := _model_name_of(model)) and runs not in names:
        names.append(runs)
    return (resolve_provider_id(provider) if provider else None), tuple(dict.fromkeys(names))


def _unique_labels(candidates: list[_Candidate]) -> None:
    """Give each candidate a label no other shares, ignoring case: its model name, then its node."""

    def tiers(candidate: _Candidate) -> list[str]:
        base = candidate.base_label
        labels = [base]
        if candidate.source_name and candidate.source_name.casefold() != base.casefold():
            labels.append(f"{base} ({candidate.source_name})")
        labels.extend([f"{base} ({candidate.id.rsplit('-', 1)[-1]})", f"{base} ({candidate.id})"])
        return list(dict.fromkeys(labels))

    options = {candidate.id: tiers(candidate) for candidate in candidates}
    level = dict.fromkeys(options, 0)
    for _ in range(4):
        labels = {cid: options[cid][min(level[cid], len(options[cid]) - 1)] for cid in options}
        counts = Counter(label.casefold() for label in labels.values())
        clashing = [cid for cid, label in labels.items() if counts[label.casefold()] > 1]
        if not clashing:
            break
        for cid in clashing:
            level[cid] += 1
    for candidate in candidates:
        candidate.label = options[candidate.id][min(level[candidate.id], len(options[candidate.id]) - 1)]


class LLMSelectorComponent(Component):
    display_name = "LLM Selector"
    description = "Routes the input to the most appropriate LLM based on OpenRouter model specifications"
    documentation: str = "https://docs.langflow.org/llm-selector"
    icon = "git-branch"

    # Constants for magic values
    MAX_DESCRIPTION_LENGTH = 500
    QUERY_PREVIEW_MAX_LENGTH = 1000

    inputs = [
        HandleInput(
            name="models",
            display_name="Language Models",
            input_types=["LanguageModel"],
            required=True,
            is_list=True,
            info="List of LLMs to route between",
        ),
        MultilineInput(
            name="input_value",
            display_name="Input",
            required=True,
            info="The input message to be routed",
        ),
        DropdownInput(
            name="judge_mode",
            display_name="Judge Mode",
            options=[_LANGUAGE_MODEL, _DECISION_MODEL],
            value=_LANGUAGE_MODEL,
            info=(
                "How the model is chosen. Language Model asks the Judge LLM for a model's number. Decision Model "
                "asks a decision model how likely each model is to be the best choice, then applies Minimum "
                "Probability and Selection Failure Action."
            ),
            real_time_refresh=True,
        ),
        HandleInput(
            name="judge_llm",
            display_name="Judge LLM",
            input_types=["LanguageModel"],
            required=True,
            info="LLM that will evaluate and select the most appropriate model",
        ),
        ModelInput(
            name="decision_model",
            display_name="Decision Model",
            model_type="decision",
            info=(
                "The decision model that rates each connected language model for this input. It uses its own "
                "provider's key from Model Providers, never a connected model's key."
            ),
            show=False,
            real_time_refresh=True,
        ),
        DropdownInput(
            name="optimization",
            display_name="Optimization",
            options=["quality", "speed", "cost", "balanced"],
            value="balanced",
            info="Optimization preference for model selection",
        ),
        FloatInput(
            name="minimum_probability",
            preserve_empty=True,
            display_name="Minimum Probability",
            value=0.5,
            info=(
                "From 0 to 1. The most likely model is used only when its probability is at least this value; "
                "otherwise Selection Failure Action applies. Two models tied for most likely always count as "
                "not sure enough."
            ),
            range_spec=RangeSpec(min=0, max=1, step=0.01),
            show=False,
        ),
        DropdownInput(
            name="selection_failure_action",
            display_name="Selection Failure Action",
            options=[_STOP, _USE_FALLBACK],
            value=_STOP,
            info=(
                "What to do when the decision model isn't sure enough, declines to answer, or fails: stop the run, "
                "or use the Fallback Model. A missing or rejected key, a blocked model, or invalid settings always "
                "stop the run. A model that fails after it is chosen also stops the run."
            ),
            show=False,
            real_time_refresh=True,
        ),
        HandleInput(
            name="fallback_model",
            display_name="Fallback Model",
            input_types=["LanguageModel"],
            required=False,
            info=(
                "The model to use when Selection Failure Action applies. Connect a model whose node is also "
                "connected to Language Models."
            ),
            show=False,
        ),
        BoolInput(
            name="use_openrouter_specs",
            display_name="Use OpenRouter Specs",
            value=True,
            info=(
                "Fetch model specifications from OpenRouter API for enhanced routing decisions. "
                "If false, only model names will be used."
            ),
            advanced=True,
        ),
        IntInput(
            name="timeout",
            display_name="API Timeout",
            value=10,
            info="Timeout for API requests in seconds",
            advanced=True,
        ),
        FloatInput(
            name="decision_timeout",
            display_name="Decision Timeout",
            value=60,
            info="How long to wait for the decision model, in seconds: more than 0 and at most 300.",
            show=False,
            advanced=True,
        ),
        BoolInput(
            name="fallback_to_first",
            display_name="Fallback to First Model",
            value=True,
            info="Use first model as fallback when routing fails",
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Output", name="output", method="route_to_model"),
        Output(
            display_name="Selected Model Info",
            name="selected_model_info",
            method="get_selected_model_info",
            types=["Data"],
        ),
        Output(
            display_name="Routing Decision",
            name="routing_decision",
            method="get_routing_decision",
        ),
    ]

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._selected_model_name: str | None = None
        self._selected_api_model_id: str | None = None
        self._routing_decision: str = ""
        self._models_api_cache: dict[str, dict[str, Any]] = {}
        self._model_name_to_api_id: dict[str, str] = {}
        self._reset_decision_state()

    def _reset_decision_state(self) -> None:
        """Decision Model mode selects once per build; every output reads that one selection."""
        self._selection: _Selection | None = None
        self._selection_error: Exception | None = None
        self._selection_stage = "eligibility"
        self._decision_evidence: dict[str, Any] | None = None
        self._evidence_logged = False
        self._judge_usage: Usage | None = None

    def _pre_run_setup(self) -> None:
        self._reset_decision_state()
        if self._is_decision_mode():
            # Language Model mode keeps its historical token accounting.
            self._token_usage = None

    def _is_decision_mode(self, mode: Any = None) -> bool:
        """Whether ``mode``, by default this selector's Judge Mode, is Decision Model; an unknown mode stops."""
        if mode is None:
            mode = getattr(self, "judge_mode", _LANGUAGE_MODEL)
        if mode not in {_LANGUAGE_MODEL, _DECISION_MODEL}:
            msg = "Unknown judge mode. Pick Language Model or Decision Model."
            raise DecisionConfigurationError(msg)
        return mode == _DECISION_MODEL

    def _selected_model_provider_policy_ids(self, parameters: Mapping[str, Any] | None = None) -> tuple[str, ...]:
        effective = dict(parameters if parameters is not None else self._parameters)
        # A Decision Model saved before switching back must never gate a Language Model run. In Decision Model mode
        # the selection checks the decision provider itself, before any request, so the evidence records a block.
        # A frozen selector can answer from cache without selecting, so its check stays before the build.
        if not self._is_decision_mode(effective.get("judge_mode")) or not getattr(self._vertex, "frozen", True):
            effective.pop("decision_model", None)
        return super()._selected_model_provider_policy_ids(effective)

    async def update_frontend_node(self, new_frontend_node: dict, current_frontend_node: dict):
        """Re-apply the saved mode's fields after a code update, which rebuilds them in Language Model mode."""
        await super().update_frontend_node(new_frontend_node, current_frontend_node)
        template = new_frontend_node.get("template", {})
        self._show_fields(template, (template.get("judge_mode") or {}).get("value"), "judge_mode")
        return new_frontend_node

    def update_build_config(self, build_config: dict, field_value: Any, field_name: str | None = None):
        if self._show_fields(build_config, field_value, field_name):
            return handle_model_input_update(
                self, build_config, field_value, field_name, model_field_name="decision_model"
            )
        return build_config

    def _show_fields(self, build_config: dict, field_value: Any, field_name: str | None) -> bool:
        """Show the fields of the Judge Mode in use; return whether it's Decision Model."""

        def current(name: str, default: Any) -> Any:
            if field_name == name:
                return field_value
            value = (build_config.get(name) or {}).get("value")
            return value if value is not None else getattr(self, name, default)

        decision_mode = self._is_decision_mode(current("judge_mode", _LANGUAGE_MODEL))
        uses_fallback = decision_mode and current("selection_failure_action", _STOP) == _USE_FALLBACK
        shown = {
            "decision_model": (decision_mode, decision_mode),
            "minimum_probability": (decision_mode, decision_mode),
            "selection_failure_action": (decision_mode, decision_mode),
            "decision_timeout": (decision_mode, False),
            "fallback_model": (uses_fallback, uses_fallback),
            "judge_llm": (not decision_mode, not decision_mode),
            "fallback_to_first": (not decision_mode, False),
        }
        for name, (show, required) in shown.items():
            if name in build_config:
                build_config[name]["show"] = show
                build_config[name]["required"] = required
        return decision_mode

    def _simplify_model_name(self, name: str) -> str:
        """Simplify model name for matching by lowercasing and removing non-alphanumerics."""
        return "".join(c.lower() for c in name if c.isalnum())

    async def _fetch_openrouter_models_data(self) -> None:
        """Fetch all models from OpenRouter API and cache them along with name mappings."""
        if self._models_api_cache and self._model_name_to_api_id:
            return

        if not self.use_openrouter_specs:
            self.log("OpenRouter specs are disabled. Skipping fetch.")
            return

        try:
            self.status = "Fetching OpenRouter model specifications..."
            self.log("Fetching all model specifications from OpenRouter API: https://openrouter.ai/api/v1/models")
            async with (
                aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.timeout)) as session,
                session.get("https://openrouter.ai/api/v1/models") as response,
            ):
                if response.status == http.HTTPStatus.OK:
                    data = await response.json()
                    models_list = data.get("data", [])

                    _models_api_cache_temp = {}
                    _model_name_to_api_id_temp = {}

                    for model_data in models_list:
                        api_model_id = model_data.get("id")
                        if not api_model_id:
                            continue

                        _models_api_cache_temp[api_model_id] = model_data
                        _model_name_to_api_id_temp[api_model_id] = api_model_id

                        api_model_name = model_data.get("name")
                        if api_model_name:
                            _model_name_to_api_id_temp[api_model_name] = api_model_id
                            simplified_api_name = self._simplify_model_name(api_model_name)
                            _model_name_to_api_id_temp[simplified_api_name] = api_model_id

                        hugging_face_id = model_data.get("hugging_face_id")
                        if hugging_face_id:
                            _model_name_to_api_id_temp[hugging_face_id] = api_model_id
                            simplified_hf_id = self._simplify_model_name(hugging_face_id)
                            _model_name_to_api_id_temp[simplified_hf_id] = api_model_id

                        if "/" in api_model_id:
                            try:
                                model_name_part_of_id = api_model_id.split("/", 1)[1]
                                if model_name_part_of_id:
                                    _model_name_to_api_id_temp[model_name_part_of_id] = api_model_id
                                    simplified_part_id = self._simplify_model_name(model_name_part_of_id)
                                    _model_name_to_api_id_temp[simplified_part_id] = api_model_id
                            except IndexError:
                                pass  # Should not happen if '/' is present

                    self._models_api_cache = _models_api_cache_temp
                    self._model_name_to_api_id = _model_name_to_api_id_temp
                    log_msg = (
                        f"Successfully fetched and cached {len(self._models_api_cache)} "
                        f"model specifications from OpenRouter."
                    )
                    self.log(log_msg)
                else:
                    err_text = await response.text()
                    self.log(f"Failed to fetch OpenRouter models: HTTP {response.status} - {err_text}")
                    self._models_api_cache = {}
                    self._model_name_to_api_id = {}
        except aiohttp.ClientError as e:
            self.log(f"AIOHTTP ClientError fetching OpenRouter models: {e!s}", "error")
            self._models_api_cache = {}
            self._model_name_to_api_id = {}
        except asyncio.TimeoutError:
            self.log("Timeout fetching OpenRouter model specifications.", "error")
            self._models_api_cache = {}
            self._model_name_to_api_id = {}
        except json.JSONDecodeError as e:
            self.log(f"JSON decode error fetching OpenRouter models: {e!s}", "error")
            self._models_api_cache = {}
            self._model_name_to_api_id = {}
        finally:
            self.status = ""

    def _get_api_model_id_for_langflow_model(self, langflow_model_name: str) -> str | None:
        """Attempt to find the OpenRouter API ID for a given Langflow model name."""
        if not langflow_model_name:
            return None

        potential_names_to_check = [langflow_model_name, self._simplify_model_name(langflow_model_name)]

        if langflow_model_name.startswith("models/"):
            name_without_prefix = langflow_model_name[len("models/") :]
            potential_names_to_check.append(name_without_prefix)
            potential_names_to_check.append(self._simplify_model_name(name_without_prefix))

        elif langflow_model_name.startswith("community_models/"):
            name_without_prefix = langflow_model_name[len("community_models/") :]
            potential_names_to_check.append(name_without_prefix)
            simplified_no_prefix = self._simplify_model_name(name_without_prefix)
            potential_names_to_check.append(simplified_no_prefix)

        elif langflow_model_name.startswith("community_models/"):
            name_without_prefix = langflow_model_name[len("community_models/") :]
            potential_names_to_check.append(name_without_prefix)
            simplified_no_prefix_comm = self._simplify_model_name(name_without_prefix)
            potential_names_to_check.append(simplified_no_prefix_comm)

        unique_names_to_check = list(dict.fromkeys(potential_names_to_check))

        for name_variant in unique_names_to_check:
            if name_variant in self._model_name_to_api_id:
                return self._model_name_to_api_id[name_variant]

        self.log(
            f"Could not map Langflow model name '{langflow_model_name}' "
            f"(tried variants: {unique_names_to_check}) to an OpenRouter API ID."
        )
        return None

    def _get_model_specs_dict(self, langflow_model_name: str) -> dict[str, Any]:
        """Get a dictionary of relevant model specifications for a given Langflow model name."""
        if not self.use_openrouter_specs or not self._models_api_cache:
            return {
                "id": langflow_model_name,
                "name": langflow_model_name,
                "description": "Specifications not available.",
            }

        api_model_id = self._get_api_model_id_for_langflow_model(langflow_model_name)

        if not api_model_id or api_model_id not in self._models_api_cache:
            log_msg = (
                f"No cached API data found for Langflow model '{langflow_model_name}' "
                f"(mapped API ID: {api_model_id}). Returning basic info."
            )
            self.log(log_msg)
            return {
                "id": langflow_model_name,
                "name": langflow_model_name,
                "description": "Full specifications not found in cache.",
            }

        model_data = self._models_api_cache[api_model_id]
        top_provider_data = model_data.get("top_provider", {})
        architecture_data = model_data.get("architecture", {})
        pricing_data = model_data.get("pricing", {})
        description = model_data.get("description", "No description available")
        truncated_description = (
            description[: self.MAX_DESCRIPTION_LENGTH - 3] + "..."
            if len(description) > self.MAX_DESCRIPTION_LENGTH
            else description
        )

        specs = {
            "id": model_data.get("id"),
            "name": model_data.get("name"),
            "description": truncated_description,
            "context_length": top_provider_data.get("context_length") or model_data.get("context_length"),
            "max_completion_tokens": (
                top_provider_data.get("max_completion_tokens") or model_data.get("max_completion_tokens")
            ),
            "tokenizer": architecture_data.get("tokenizer"),
            "input_modalities": architecture_data.get("input_modalities", []),
            "output_modalities": architecture_data.get("output_modalities", []),
            "pricing_prompt": pricing_data.get("prompt"),
            "pricing_completion": pricing_data.get("completion"),
            "is_moderated": top_provider_data.get("is_moderated"),
            "supported_parameters": model_data.get("supported_parameters", []),
        }
        return {k: v for k, v in specs.items() if v is not None}

    def _create_system_prompt(self) -> str:
        """Create system prompt for the judge LLM."""
        return """\
You are an expert AI model selection specialist. Your task is to analyze the user's input query,
their optimization preference, and a list of available models with their specifications,
then select the most appropriate model.

Each model will be presented as a JSON object with its capabilities and characteristics.

Your decision should be based on:
1. Task complexity and requirements derived from the user's query.
2. Context length needed for the input.
3. Model capabilities (e.g., context window, input/output modalities, tokenizer).
4. Pricing considerations, if relevant to the optimization preference.
5. User's stated optimization preference (quality, speed, cost, balanced).

Return ONLY the index number (0, 1, 2, etc.) of the best model from the provided list.
Do not provide any explanation or reasoning, just the index number.
If multiple models seem equally suitable according to the preference, you may pick the first one that matches.
If no model seems suitable, pick the first model in the list (index 0) as a fallback."""

    async def route_to_model(self) -> Message:
        """Main routing method."""
        if self._is_decision_mode():
            try:
                return await self._generate(await self._select())
            finally:
                self._log_evidence()
        if not self.models or not self.input_value or not self.judge_llm:
            error_msg = "Missing required inputs: models, input_value, or judge_llm"
            self.status = error_msg
            self.log(f"Validation Error: {error_msg}", "error")
            raise ValueError(error_msg)

        successful_result: Message | None = None
        config_dict = {
            "display_name": self.display_name,
            "get_project_name": self.get_project_name,
            "get_langchain_callbacks": self.get_langchain_callbacks,
        }
        try:
            self.log(f"Starting model routing with {len(self.models)} available Langflow models.")
            self.log(f"Optimization preference: {self.optimization}")
            self.log(f"Input length: {len(self.input_value)} characters")

            if self.use_openrouter_specs and not self._models_api_cache:
                await self._fetch_openrouter_models_data()

            system_prompt_content = self._create_system_prompt()
            system_message = {"role": "system", "content": system_prompt_content}

            self.status = "Analyzing available models and preparing specifications..."
            model_specs_for_judge = []
            for i, langflow_model_instance in enumerate(self.models):
                langflow_model_name = get_model_name(langflow_model_instance)
                if not langflow_model_name:
                    self.log(f"Warning: Could not determine name for model at index {i}. Using placeholder.", "warning")
                    spec_dict = {
                        "id": f"unknown_model_{i}",
                        "name": f"Unknown Model {i}",
                        "description": "Name could not be determined.",
                    }
                else:
                    spec_dict = self._get_model_specs_dict(langflow_model_name)

                model_specs_for_judge.append({"index": i, "langflow_name": langflow_model_name, "specs": spec_dict})
                self.log(
                    f"Prepared specs for Langflow model {i} ('{langflow_model_name}'): {spec_dict.get('name', 'N/A')}"
                )

            estimated_tokens = len(self.input_value.split()) * 1.3
            self.log(f"Estimated input tokens: {int(estimated_tokens)}")

            query_preview = self.input_value[: self.QUERY_PREVIEW_MAX_LENGTH]
            if len(self.input_value) > self.QUERY_PREVIEW_MAX_LENGTH:
                query_preview += "..."

            user_message_content = f"""User Query: "{query_preview}"
Optimization Preference: {self.optimization}
Estimated Input Tokens: ~{int(estimated_tokens)}

Available Models (JSON list):
{json.dumps(model_specs_for_judge, indent=2)}

Based on the user query, optimization preference, and the detailed model specifications,
select the index of the most appropriate model.
Return ONLY the index number:"""

            user_message = {"role": "user", "content": user_message_content}

            self.log("Requesting model selection from judge LLM...")
            self.status = "Judge LLM analyzing options..."

            callbacks = self.get_langchain_callbacks()
            with callback_invocation_scope(callbacks):
                response = await self.judge_llm.ainvoke([system_message, user_message], config={"callbacks": callbacks})
            self._token_usage = accumulate_usage(self._token_usage, extract_usage_from_message(response))
            selected_index, chosen_model_instance = self._parse_judge_response(response.content.strip())
            self._selected_model_name = get_model_name(chosen_model_instance)
            if self._selected_model_name:
                self._selected_api_model_id = (
                    self._get_api_model_id_for_langflow_model(self._selected_model_name) or self._selected_model_name
                )
            else:
                self._selected_api_model_id = "unknown_model"

            specs_source = (
                "OpenRouter API"
                if self.use_openrouter_specs and self._models_api_cache
                else "Basic (Langflow model names only)"
            )
            self._routing_decision = f"""Model Selection Decision:
- Selected Model Index: {selected_index}
- Selected Langflow Model Name: {self._selected_model_name}
- Selected API Model ID (if resolved): {self._selected_api_model_id}
- Optimization Preference: {self.optimization}
- Input Query Length: {len(self.input_value)} characters (~{int(estimated_tokens)} tokens)
- Number of Models Considered: {len(self.models)}
- Specifications Source: {specs_source}"""

            log_msg = (
                f"DECISION by Judge LLM: Selected model index {selected_index} -> "
                f"Langflow Name: '{self._selected_model_name}', API ID: '{self._selected_api_model_id}'"
            )
            self.log(log_msg)

            self.status = f"Generating response with: {self._selected_model_name}"
            input_message_obj = Message(text=self.input_value)

            raw_result = get_chat_result(
                runnable=chosen_model_instance,
                input_value=input_message_obj,
                config=config_dict,
                token_usage_callback=lambda msg: setattr(
                    self, "_token_usage", accumulate_usage(self._token_usage, extract_usage_from_message(msg))
                ),
            )
            result = Message(text=str(raw_result)) if not isinstance(raw_result, Message) else raw_result

            self.status = f"Successfully routed to: {self._selected_model_name}"
            successful_result = result

        except (ValueError, TypeError, AttributeError, KeyError, RuntimeError) as e:
            error_msg = f"Routing error: {type(e).__name__} - {e!s}"
            self.log(f"{error_msg}", "error")
            self.log("Detailed routing error occurred. Check logs for details.", "error")
            self.status = error_msg

            if self.fallback_to_first and self.models:
                self.log("Activating fallback to first model due to error.", "warning")
                chosen_model_instance = self.models[0]
                self._selected_model_name = get_model_name(chosen_model_instance)
                if self._selected_model_name:
                    mapped_id = self._get_api_model_id_for_langflow_model(self._selected_model_name)
                    self._selected_api_model_id = mapped_id or self._selected_model_name
                else:
                    self._selected_api_model_id = "fallback_model"
                self._routing_decision = f"""Fallback Decision:
- Error During Routing: {error_msg}
- Fallback Model Langflow Name: {self._selected_model_name}
- Fallback Model API ID (if resolved): {self._selected_api_model_id}
- Reason: Automatic fallback enabled"""

                self.status = f"Fallback: Using {self._selected_model_name}"
                input_message_obj = Message(text=self.input_value)

                raw_fallback_result = get_chat_result(
                    runnable=chosen_model_instance,
                    input_value=input_message_obj,
                    config=config_dict,
                    token_usage_callback=lambda msg: setattr(
                        self, "_token_usage", accumulate_usage(self._token_usage, extract_usage_from_message(msg))
                    ),
                )
                if not isinstance(raw_fallback_result, Message):
                    successful_result = Message(text=str(raw_fallback_result))
                else:
                    successful_result = raw_fallback_result
            else:
                self.log("No fallback model available or fallback disabled. Raising error.", "error")
                raise

        if successful_result is None:
            error_message = "Unexpected state in route_to_model: No result produced."
            self.log(f"Error: {error_message}", "error")
            raise RuntimeError(error_message)
        return successful_result

    def _parse_judge_response(self, response_content: str) -> tuple[int, Any]:
        """Parse the judge's response to extract model index."""
        try:
            cleaned_response = "".join(filter(str.isdigit, response_content.strip()))
            if not cleaned_response:
                self.log(f"Judge LLM response was non-numeric: '{response_content}'. Defaulting to index 0.", "warning")
                return 0, self.models[0]

            selected_index = int(cleaned_response)

            if 0 <= selected_index < len(self.models):
                self.log(f"Judge LLM selected index: {selected_index}")
                return selected_index, self.models[selected_index]
            log_msg = (
                f"Judge LLM selected index {selected_index} is out of bounds "
                f"(0-{len(self.models) - 1}). Defaulting to index 0."
            )
            self.log(log_msg, "warning")
            return 0, self.models[0]

        except ValueError:
            self.log(
                f"Could not parse judge LLM response to integer: '{response_content}'. Defaulting to index 0.",
                "warning",
            )
            return 0, self.models[0]
        except (AttributeError, IndexError) as e:
            self.log(f"Error parsing judge response '{response_content}': {e!s}. Defaulting to index 0.", "error")
            return 0, self.models[0]

    async def get_selected_model_info(self) -> list[Data]:
        """Return detailed information about the selected model as a list of Data objects."""
        if self._is_decision_mode():
            try:
                return self._decision_model_info(await self._select())
            finally:
                self._log_evidence()
        if self._selected_model_name:
            specs_dict = self._get_model_specs_dict(self._selected_model_name)
            if "langflow_name" not in specs_dict:
                specs_dict["langflow_model_name_used_for_lookup"] = self._selected_model_name
            if self._selected_api_model_id and specs_dict.get("id") != self._selected_api_model_id:
                specs_dict["resolved_api_model_id"] = self._selected_api_model_id
            data_output = [Data(data=specs_dict)]
            self.status = data_output
            return data_output

        data_output = [Data(data={"info": "No model selected yet - run the router first."})]
        self.status = data_output
        return data_output

    async def get_routing_decision(self) -> Message:
        """Return the comprehensive routing decision explanation."""
        if self._is_decision_mode():
            try:
                message_output = _text_message(self._decision_summary(await self._select()))
            finally:
                self._log_evidence()
            self.status = message_output
            return message_output
        if self._routing_decision:
            message_output = Message(text=f"{self._routing_decision}")
            self.status = message_output
            return message_output

        message_output = Message(text="No routing decision made yet - run the router first.")
        self.status = message_output
        return message_output

    # Decision Model mode: select once per build, then generate with the selected model only.

    def _new_evidence(self) -> dict[str, Any]:
        """A superset of the Smart Router's decision evidence, so the inspection view reads it as is."""
        return {
            "producer": "llm_selector",
            "kind": "choice",
            "question": None,
            "options": [],
            "candidates": [],
            "minimum_probability": None,
            "route_thresholds": {},
            "error_action": self.selection_failure_action,
            "fallback_candidate": None,
            "reason": None,
            "top_outcome": None,
            "applied_threshold": None,
            "selection_source": None,
            "activated_branch": None,
            "result": None,
            "error": None,
            "judgment": None,
            "generation": None,
        }

    def _evidence_snapshot(self) -> dict[str, Any] | None:
        if self._decision_evidence is None:
            return None
        return self._sanitize_secret_values(deepcopy(self._decision_evidence))

    def _log_evidence(self) -> None:
        """Log the evidence once per build, after the first output that used it, stopped runs included."""
        if self._decision_evidence is None or self._evidence_logged:
            return
        self._evidence_logged = True
        self.log(self._evidence_snapshot(), name="Decision evidence")

    def _build_artifact(self, result):
        """Attach the evidence to message outputs, as the Smart Router does; Selected Model Info already holds it."""
        artifact = super()._build_artifact(result)
        if self._decision_evidence is not None and isinstance(result, Message):
            artifact["raw"] = {"message": artifact["raw"], "decision": self._evidence_snapshot()}
            artifact["type"] = "object"
        return artifact

    def _record_failure(
        self, evidence: dict[str, Any], stage: str, exc: Exception, *, set_reason: bool = True
    ) -> dict[str, Any]:
        """Record ``exc`` as the run's error and return that entry, so the stage can keep its own copy."""
        if isinstance(exc, PermissionError):
            reason = category = "permission_denied"
        elif isinstance(exc, DecisionConfigurationError):
            reason = category = "configuration_error"
        elif isinstance(exc, ModelSelectionUncertainError):
            reason, category = exc.reason, "uncertain"
        elif isinstance(exc, DecisionEvaluationError):
            reason = "refusal" if exc.category == "refusal" else "evaluation_error"
            category = exc.category
        else:
            reason, category = None, "unexpected_error"
        if set_reason and reason is not None:
            evidence["reason"] = reason
        error = {"stage": stage, "category": category, "message": self._sanitize_secret_values(str(exc))}
        evidence["error"] = error
        return error

    async def _select(self) -> _Selection:
        """Choose the generating model once per build; a stopped selection stops every output."""
        if self._selection is not None:
            return self._selection
        if self._selection_error is not None:
            raise self._selection_error
        evidence = self._new_evidence()
        self._decision_evidence = evidence
        self._selection_stage = "eligibility"
        try:
            self._selection = await self._run_selection(evidence)
        except Exception as exc:
            self._selection_error = exc
            if evidence["error"] is None:
                self._record_failure(evidence, self._selection_stage, exc)
            raise
        return self._selection

    def _decision_settings(self) -> tuple[str, float, float, str, str]:
        """The action, threshold, timeout, question and input, or a configuration error naming the field."""
        action = self.selection_failure_action
        if action not in {_STOP, _USE_FALLBACK}:
            msg = "Unknown Selection Failure Action. Pick Stop with error or Use fallback model."
            raise DecisionConfigurationError(msg)
        threshold = validate_probability(self.minimum_probability)
        timeout = self.decision_timeout
        try:
            seconds = float("nan") if isinstance(timeout, bool) else float(timeout)
        except (TypeError, ValueError):
            seconds = float("nan")
        if not isfinite(seconds) or seconds <= 0 or seconds > MAX_TIMEOUT:
            msg = f"Decision Timeout must be more than 0 and at most {MAX_TIMEOUT} seconds."
            raise DecisionConfigurationError(msg)
        question = _DECISION_QUESTIONS.get(self.optimization)
        if question is None:
            msg = "Unknown Optimization. Pick quality, speed, cost, or balanced."
            raise DecisionConfigurationError(msg)
        text = self.input_value.text if isinstance(self.input_value, Message) else self.input_value
        if not isinstance(text, str) or not text.strip():
            msg = "Enter an Input for the selected model to answer."
            raise DecisionConfigurationError(msg)
        return action, threshold, seconds, question, text

    async def _run_selection(self, evidence: dict[str, Any]) -> _Selection:
        action, threshold, timeout, question, text = self._decision_settings()
        evidence.update(minimum_probability=threshold, question=question)
        candidates = self._candidates()
        evidence["candidates"] = [candidate.evidence() for candidate in candidates]
        invalid = next((candidate for candidate in candidates if candidate.status == "invalid"), None)
        if invalid is not None:
            msg = f"{invalid.label} isn't a language model. Connect only language models to Language Models."
            raise DecisionConfigurationError(msg)
        eligible = [candidate for candidate in candidates if candidate.status == "eligible"]
        try:
            # Before any billed call: a blocked model stops the run even when a fallback is set.
            await self._require_allowed(eligible)
        finally:
            evidence["candidates"] = [candidate.evidence() for candidate in candidates]
        if not eligible:
            msg = (
                "None of the models connected to Language Models ran, so there is no model to choose. Check the "
                "branches that feed Language Models."
                if candidates
                else "Connect at least one language model to Language Models."
            )
            raise DecisionConfigurationError(msg)
        fallback = self._fallback_candidate(candidates, action)
        evidence.update(
            fallback_candidate=fallback.id if fallback else None,
            options=[{"id": c.id, "label": c.label, "description": ""} for c in eligible],
            route_thresholds=dict.fromkeys((c.id for c in eligible), threshold),
        )
        await self._require_decision_provider()
        if len(eligible) == 1:
            only = eligible[0]
            evidence.update(
                reason="only_eligible_candidate", selection_source="only_candidate", activated_branch=only.id
            )
            return _Selection(only, "only_candidate", "only_eligible_candidate")

        self._selection_stage = "judgment"
        if self.use_openrouter_specs and not self._models_api_cache:
            await self._fetch_openrouter_models_data()
        options = [{"id": c.id, "label": c.label, "description": self._spec_summary(c)} for c in eligible]
        evidence["options"] = options
        request = decision_request(kind="choice", question=question, context=text, options=options)
        stop = action == _STOP
        judgment: dict[str, Any] = {"duration_ms": None, "usage": None, "error": None}
        evidence["judgment"] = judgment
        started = time.perf_counter()
        self.status = "Decision model rating the connected models..."
        try:
            # Synchronous HTTP: keep it off the event loop. Only the decision provider's own key is used.
            result = await asyncio.to_thread(
                evaluate_decision,
                request,
                model=self.decision_model,
                user_id=self.user_id,
                request_variables=request_variables_of(self),
                timeout=timeout,
            )
        except Exception as exc:
            # The judgment keeps its own copy: when the fallback then fails to answer, that error replaces the
            # run's error, and this one must still say why the fallback ran.
            judgment["error"] = self._record_failure(evidence, "judgment", exc)
            if stop or not isinstance(exc, DecisionEvaluationError):
                raise
            return self._use_fallback(evidence, cast("_Candidate", fallback), "evaluation_error")
        finally:
            judgment["duration_ms"] = round((time.perf_counter() - started) * 1000)

        # A refusal is billed too, so its tokens count whatever the policy does next.
        usage = decision_token_usage(result)
        self._judge_usage = self._token_usage = usage
        judgment["usage"] = usage.model_dump() if usage else None
        evidence["result"] = result.model_dump(exclude_none=True)
        if result.status == "refusal":
            evidence["reason"] = "refusal"
            if stop:
                msg = (
                    f"{result.provider} declined to choose a model. Rephrase the input, or set Selection Failure "
                    "Action to Use fallback model."
                )
                raise DecisionEvaluationError(msg, category="refusal")
            return self._use_fallback(evidence, cast("_Candidate", fallback), "refusal")
        # The provider adapter validated the answer for this request, so every option has a probability.
        acceptance = accept_top_outcome(cast("Mapping[str, float]", result.probabilities), evidence["route_thresholds"])
        evidence.update(top_outcome=acceptance.top_outcome, applied_threshold=acceptance.applied_threshold)
        by_id = {candidate.id: candidate for candidate in eligible}
        if acceptance.winner is not None:
            winner = by_id[acceptance.winner]
            evidence.update(reason="accepted", selection_source="decision", activated_branch=winner.id)
            return _Selection(winner, "decision", "accepted", acceptance.top_probability)
        evidence["reason"] = acceptance.reason
        if stop:
            raise ModelSelectionUncertainError(self._uncertain_message(acceptance, by_id), reason=acceptance.reason)
        return self._use_fallback(evidence, cast("_Candidate", fallback), acceptance.reason)

    @staticmethod
    def _use_fallback(evidence: dict[str, Any], fallback: _Candidate, reason: str) -> _Selection:
        # The reason stays the one that led here; selection_source says the fallback ran.
        evidence.update(reason=reason, selection_source="fallback", activated_branch=fallback.id)
        return _Selection(fallback, "fallback", reason)

    @staticmethod
    def _uncertain_message(acceptance: Acceptance, by_id: dict[str, _Candidate]) -> str:
        if acceptance.top_outcome is None:
            # A tie never passes, whatever the threshold, so lowering it is no fix.
            return (
                "The decision model rated two or more models equally likely "
                f"({acceptance.top_probability:.2f}), so no model was chosen. A tie never selects a model. Set "
                "Selection Failure Action to Use fallback model, or connect models that differ more."
            )
        return (
            f"The decision model wasn't sure enough to choose a model: the most likely, "
            f"{by_id[acceptance.top_outcome].label}, has probability {acceptance.top_probability:.2f}, below the "
            f"Minimum Probability of {acceptance.applied_threshold}. Lower Minimum Probability, or set Selection "
            "Failure Action to Use fallback model."
        )

    def _incoming_sources(self, param: str) -> list[tuple[Any, Any]]:
        """(edge, source vertex) for each connection into ``param``, in the graph's order."""
        vertex = self._vertex
        graph = getattr(vertex, "graph", None)
        if vertex is None or graph is None:
            return []
        pairs = []
        for edge in getattr(vertex, "incoming_edges", None) or []:
            if getattr(edge, "target_param", None) != param:
                continue
            try:
                pairs.append((edge, graph.get_vertex(edge.source_id)))
            except ValueError:
                continue
        return pairs

    @staticmethod
    def _built_values(source: Any, handle: str | None) -> list[Any]:
        """What a built source vertex sent through ``handle``, as the list input received it."""
        values: list[Any] = []
        component = getattr(source, "custom_component", None)
        if component is not None and handle:
            try:
                value = component.get_output(handle).value
            except (ValueError, AttributeError):
                value = UNDEFINED
            if value is not UNDEFINED:
                values.append(value)
        results = getattr(source, "results", None)
        if isinstance(results, dict) and handle in results:
            values.append(results[handle])
        flat: list[Any] = []
        for value in values:
            flat.extend(value if isinstance(value, list) else [value])
        return flat

    def _candidates(self) -> list[_Candidate]:
        """Every model connected to Language Models, by node ID, with what makes each eligible or not.

        A model is matched to the node output that built it by object identity, because the list input
        skips nodes that never ran, so a position can't name a node. A node that feeds Language Models
        from one output is named by its node ID; one that feeds it from several outputs gets
        ``<node ID>:<output>`` for each. Without a graph, models take ``model_1``, ``model_2`` and so on.
        """
        models = self.models if isinstance(self.models, list) else [self.models] if self.models else []
        excluded = getattr(getattr(self._vertex, "graph", None), "conditionally_excluded_vertices", None) or set()
        edges = [
            (source, getattr(edge.source_handle, "name", None)) for edge, source in self._incoming_sources("models")
        ]
        handles: dict[str, set[str | None]] = {}
        for source, handle in edges:
            handles.setdefault(source.id, set()).add(handle)
        sources: dict[int, tuple[str, Any, str | None]] = {}
        stale: set[int] = set()
        unavailable: dict[str, tuple[Any, str | None]] = {}
        for source, handle in edges:
            candidate_id = source.id if len(handles[source.id]) == 1 else f"{source.id}:{handle}"
            built = getattr(source, "built", False)
            if source.id in excluded or not built:
                unavailable.setdefault(candidate_id, (source, handle))
                if built:
                    # The list input skips only an excluded node that never built. One that built earlier, such
                    # as on an earlier loop pass, still passes on that result, which must never be offered.
                    stale.update(id(value) for value in self._built_values(source, handle))
                continue
            for value in self._built_values(source, handle):
                sources.setdefault(id(value), (candidate_id, source, handle))
        candidates: list[_Candidate] = []
        seen: set[str] = set()
        for position, model in enumerate(models, start=1):
            match = sources.get(id(model))
            if match is None and id(model) in stale:
                continue
            candidate_id, source, handle = match or (f"model_{position}", None, None)
            if candidate_id in seen:
                continue
            seen.add(candidate_id)
            component = getattr(source, "custom_component", None)
            provider, names = _policy_identity(component, model)
            source_name = getattr(source, "display_name", None)
            name = _model_name_of(model)
            is_model = hasattr(model, "invoke") or hasattr(model, "ainvoke")
            candidates.append(
                _Candidate(
                    id=candidate_id,
                    model=model,
                    base_label=name or source_name or f"Model {position}",
                    source_name=source_name,
                    provider=provider,
                    model_name=name or (names[0] if names else None),
                    policy_names=names,
                    status="eligible" if is_model else "invalid",
                    status_reason=None if is_model else "not_a_language_model",
                    source=(source.id, handle) if source is not None else None,
                )
            )
        for candidate_id, (source, handle) in unavailable.items():
            if candidate_id in seen:
                continue
            seen.add(candidate_id)
            provider, names = _policy_identity(
                getattr(source, "custom_component", None), None, getattr(source, "params", None)
            )
            source_name = getattr(source, "display_name", None)
            candidates.append(
                _Candidate(
                    id=candidate_id,
                    model=None,
                    base_label=(names[0] if names else None) or source_name or source.id,
                    source_name=source_name,
                    provider=provider,
                    model_name=names[0] if names else None,
                    policy_names=names,
                    status="unavailable",
                    status_reason="excluded" if source.id in excluded else "not_built",
                    source=(source.id, handle),
                )
            )
        _unique_labels(candidates)
        return candidates

    async def _require_allowed(self, candidates: list[_Candidate]) -> None:
        """Check each candidate's provider and model against a fresh USE policy snapshot; a block stops the run."""
        checked = [candidate for candidate in candidates if candidate.provider]
        if not checked:
            return
        from lfx.services.model_provider_policy import ModelProviderPolicyPurpose, aresolve_model_provider_policy

        snapshot = await aresolve_model_provider_policy(
            user_id=self.user_id,
            providers=list(dict.fromkeys(cast("str", candidate.provider) for candidate in checked)),
            purpose=ModelProviderPolicyPurpose.USE,
        )
        first_error: PermissionError | None = None
        for candidate in checked:
            provider = cast("str", candidate.provider)
            try:
                if not candidate.policy_names:
                    snapshot.require(provider)
                for name in candidate.policy_names:
                    snapshot.require_model(provider, name, model_type="llm")
            except PermissionError as exc:
                candidate.status, candidate.status_reason = "blocked", "model_provider_policy"
                first_error = first_error or exc
        if first_error is not None:
            raise first_error

    async def _require_decision_provider(self) -> None:
        """Stop when policy blocks the decision model's provider, even when one candidate needs no decision."""
        from lfx.services.model_provider_policy import ModelProviderPolicyPurpose, aresolve_model_provider_policy

        providers = raw_model_provider_names(["decision_model"], {"decision_model": self.decision_model})
        if not providers:
            return
        snapshot = await aresolve_model_provider_policy(
            user_id=self.user_id, providers=list(providers), purpose=ModelProviderPolicyPurpose.USE
        )
        self._selection_stage = "judgment"
        for provider in providers:
            snapshot.require(provider)
        self._selection_stage = "eligibility"

    def _fallback_candidate(self, candidates: list[_Candidate], action: str) -> _Candidate | None:
        """The builder's fallback, checked before any judge call: connected, a candidate, and able to run."""
        if action != _USE_FALLBACK:
            return None
        edges = self._incoming_sources("fallback_model")
        if edges:
            # The same node and output that feed Language Models, so a node with several models picks the right one.
            edge, source = edges[0]
            key = (source.id, getattr(edge.source_handle, "name", None))
            candidate = next((c for c in candidates if c.source == key), None)
        else:
            value = self.fallback_model
            if value is None or value == "":
                msg = "Connect a Fallback Model, or set Selection Failure Action to Stop with error."
                raise DecisionConfigurationError(msg)
            candidate = next((c for c in candidates if c.model is value), None)
        if candidate is None:
            msg = "Connect the Fallback Model's node to Language Models too, so it is one of the models to choose from."
            raise DecisionConfigurationError(msg)
        if candidate.status != "eligible":
            msg = (
                f"The Fallback Model, {candidate.label}, didn't run, so it can't be used. Pick a Fallback Model "
                "that always runs, or set Selection Failure Action to Stop with error."
            )
            raise DecisionConfigurationError(msg)
        return candidate

    def _spec_summary(self, candidate: _Candidate) -> str:
        """A short description from the cached OpenRouter specs, or empty when there are none."""
        if not self.use_openrouter_specs or not self._models_api_cache:
            return ""
        specs = self._get_model_specs_dict(candidate.model_name or candidate.label)
        parts = []
        if specs.get("context_length"):
            parts.append(f"Context {specs['context_length']} tokens")
        for key, noun in (("pricing_prompt", "prompt"), ("pricing_completion", "completion")):
            try:
                per_million = float(specs[key]) * 1_000_000
            except (KeyError, TypeError, ValueError):
                continue
            if isfinite(per_million) and per_million >= 0:
                parts.append(f"${per_million:.4g} per 1M {noun} tokens")
        for key, noun in (("input_modalities", "Input"), ("output_modalities", "Output")):
            if isinstance(specs.get(key), list) and specs[key]:
                parts.append(f"{noun}: {', '.join(str(item) for item in specs[key])}")
        summary = "; ".join(parts)
        if len(summary) > self.MAX_DESCRIPTION_LENGTH:
            summary = summary[: self.MAX_DESCRIPTION_LENGTH - 3] + "..."
        return summary

    async def _generate(self, selection: _Selection) -> Message:
        """Run the selected model. Its failure is a generation error and never falls back to another model."""
        candidate = selection.candidate
        evidence = cast("dict[str, Any]", self._decision_evidence)
        generation: dict[str, Any] = {
            "status": None,
            "candidate_id": candidate.id,
            "duration_ms": None,
            "usage": None,
            "error": None,
        }
        evidence["generation"] = generation
        try:
            # The policy can change after judgment; check the chosen model again before it runs.
            await self._require_allowed([candidate])
        except PermissionError as exc:
            generation["status"] = "error"
            evidence["candidates"] = [
                candidate.evidence() if entry["id"] == candidate.id else entry for entry in evidence["candidates"]
            ]
            generation["error"] = self._record_failure(evidence, "generation", exc, set_reason=False)
            raise
        self.status = f"Generating response with: {candidate.label}"
        config = {
            "display_name": self.display_name,
            "get_project_name": self.get_project_name,
            "get_langchain_callbacks": self.get_langchain_callbacks,
        }
        usage: Usage | None = None

        def record_usage(message: Any) -> None:
            nonlocal usage
            usage = accumulate_usage(usage, extract_usage_from_message(message))

        started = time.perf_counter()
        try:
            # Synchronous model call: keep it off the event loop. The worker thread copies the context, so the
            # tracing callbacks still see this run.
            raw = await asyncio.to_thread(
                get_chat_result,
                runnable=candidate.model,
                input_value=_text_message(self._decision_settings()[4]),
                config=config,
                token_usage_callback=record_usage,
            )
        except Exception as exc:
            generation.update(status="error", duration_ms=round((time.perf_counter() - started) * 1000))
            message = self._generation_failure(selection, exc)
            # The run's error is now this one; the judgment keeps its own, if it failed before the fallback ran.
            evidence["error"] = generation["error"] = {
                "stage": "generation",
                "category": "generation_error",
                "message": message,
            }
            # Judge tokens were spent even though the answer failed.
            self._token_usage = self._judge_usage
            raise ModelSelectionGenerationError(
                message, candidate_id=candidate.id, selection_source=selection.source
            ) from exc
        generation.update(
            status="success",
            duration_ms=round((time.perf_counter() - started) * 1000),
            usage=usage.model_dump() if usage else None,
        )
        self._token_usage = _add_usage(self._judge_usage, usage)
        self.status = f"Successfully routed to: {candidate.label}"
        return raw if isinstance(raw, Message) else _text_message(str(raw))

    def _generation_failure(self, selection: _Selection, exc: Exception) -> str:
        label, error = selection.candidate.label, self._sanitize_secret_values(str(exc)) or type(exc).__name__
        if selection.source == "decision":
            return (
                f"The selected model {label} failed to answer: {error}. The decision model chose it with "
                f"probability {selection.probability:.2f}."
            )
        if selection.source == "fallback":
            because = _REASON_TEXT.get(selection.reason, selection.reason)
            return f"The fallback model {label} failed to answer: {error}. It was used because {because}."
        return f"The only available model, {label}, failed to answer: {error}."

    def _decision_model_info(self, selection: _Selection) -> list[Data]:
        candidate = selection.candidate
        name = candidate.model_name or candidate.label
        specs = self._get_model_specs_dict(name)
        specs["langflow_model_name_used_for_lookup"] = name
        resolved = self._get_api_model_id_for_langflow_model(name) if self._models_api_cache else None
        if resolved and specs.get("id") != resolved:
            specs["resolved_api_model_id"] = resolved
        specs.update(
            candidate_id=candidate.id,
            provider=candidate.provider,
            selection_source=selection.source,
            reason=selection.reason,
            decision=self._evidence_snapshot(),
        )
        data_output = [Data(data=specs)]
        self.status = data_output
        return data_output

    def _decision_summary(self, selection: _Selection) -> str:
        evidence = cast("dict[str, Any]", self._decision_evidence)
        candidate = selection.candidate
        result = evidence.get("result") or {}
        judgment_error = (evidence.get("judgment") or {}).get("error")
        if result:
            judge = f"{result['provider']} {result['model']}"
        elif judgment_error:
            # Called, but no answer came back, so the fallback answers.
            judge = f"Failed ({judgment_error['category']})"
        else:
            judge = "Not called"
        probabilities = result.get("probabilities") or {}
        probability = probabilities.get(candidate.id)
        generation = evidence.get("generation") or {}
        eligible = sum(1 for entry in evidence["candidates"] if entry["status"] == "eligible")
        specs_source = (
            "OpenRouter API"
            if self.use_openrouter_specs and self._models_api_cache
            else "Basic (Langflow model names only)"
        )
        text = self._decision_settings()[4]
        return f"""Model Selection Decision:
- Judge Mode: {_DECISION_MODEL}
- Selected Candidate ID: {candidate.id}
- Selected Langflow Model Name: {candidate.model_name or candidate.label}
- Selection Source: {selection.source}
- Selection Reason: {selection.reason}
- Decision Model: {judge}
- Selected Model Probability: {f"{probability:.2f}" if probability is not None else "Not rated"}
- Minimum Probability: {evidence["minimum_probability"]}
- Selection Failure Action: {self.selection_failure_action}
- Optimization Preference: {self.optimization}
- Input Query Length: {len(text)} characters
- Number of Models Considered: {eligible} eligible of {len(evidence["candidates"])} connected
- Specifications Source: {specs_source}
- Generation: {generation.get("status") or "Not run"}"""
