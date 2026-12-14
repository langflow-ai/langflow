"""Route each request to the cheapest connected model predicted to keep answer quality."""

from __future__ import annotations

from typing import Any

from lfx.base.models.chat_result import get_chat_result
from lfx.base.models.model_utils import get_model_name
from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, HandleInput, MessageInput, MessageTextInput, Output, SecretStrInput, StrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.schema.token_usage import accumulate_usage, extract_usage_from_message

from lfx_bundles.tensorust.tensorust_common import (
    DEFAULT_TIMEOUT_SECONDS,
    ROUTER_BASE_URL,
    ROUTER_DOCS_URL,
    TensorustAPIError,
    router_headers,
    secret_value,
    tensorust_request,
)

MIN_CANDIDATES = 2


def model_aliases(catalog: dict[str, Any]) -> dict[str, str]:
    """Map every name a routable model goes by (lowercase) to its router id.

    The router lists each model with its own id (``openai/gpt-4o-mini``) and the ids
    OpenRouter, Vercel, LiteLLM, Bedrock and Cloudflare use for it. The bare name after
    the last ``/`` is accepted too, which is what most Langflow model components report.
    """
    out: dict[str, str] = {}
    for model in catalog.get("models") or []:
        if not isinstance(model, dict) or not model.get("id"):
            continue
        model_id = str(model["id"])
        names = [model_id, *(v for v in (model.get("aliases") or {}).values() if v)]
        for name in names:
            key = str(name).lower()
            out.setdefault(key, model_id)
            out.setdefault(key.rsplit("/", 1)[-1], model_id)
    return out


def list_price(catalog: dict[str, Any], model_id: str) -> float:
    """Input plus output list price per million tokens, for picking the default baseline."""
    for model in catalog.get("models") or []:
        if isinstance(model, dict) and model.get("id") == model_id:
            price = model.get("price") or {}
            return float(price.get("input_per_1m") or 0) + float(price.get("output_per_1m") or 0)
    return 0.0


def routing_messages(input_value: Any, system_message: str | None) -> list[dict[str, str]]:
    """Text-only messages for the routing request.

    Uses the input's text and the system message only, so images and files are never sent, and
    never loads the input's prompt, so the chosen model receives the input unchanged.
    """
    text = input_value.text if isinstance(input_value, Message) else input_value
    text = text.strip() if isinstance(text, str) else ""
    messages = []
    if system_message and str(system_message).strip():
        messages.append({"role": "system", "content": str(system_message).strip()})
    if text:
        messages.append({"role": "user", "content": text})
    return messages


class TensorustRouterComponent(Component):
    """Pick, per request, which connected model answers.

    The Tensorust router predicts each candidate's answer quality for the prompt and its
    cost, and picks the cheapest one that holds quality. Only the message text and the
    candidate model ids are sent; the chosen model then runs inside Langflow with its own
    credentials. Models the router does not know are left out of the choice. If the router
    is unreachable, the first connected model answers, so routing never blocks a flow.

    Without an API key the router answers as a rate-limited demo. With a key, the token
    usage of each routed call is reported back and Tensorust bills 20% of the measured
    saving against the baseline model's list price (no saving, no fee).
    """

    display_name = "Tensorust Router"
    description = "Send each request to the cheapest connected model predicted to keep answer quality."
    documentation: str = ROUTER_DOCS_URL
    icon = "Tensorust"
    name = "TensorustRouter"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._selected_model_name: str | None = None
        self._decision: dict[str, Any] = {}
        self._routed_key: tuple[Any, ...] | None = None

    inputs = [
        MessageInput(name="input_value", display_name="Input", required=True),
        MessageTextInput(
            name="system_message",
            display_name="System Message",
            info="System message to pass to the model.",
        ),
        HandleInput(
            name="models",
            display_name="Language Models",
            input_types=["LanguageModel"],
            required=True,
            is_list=True,
            info="Link the models to route between. The first one answers when no routing decision is made.",
        ),
        SecretStrInput(
            name="api_key",
            display_name="Tensorust Router API Key",
            info="Optional trk_ key. Without one the router answers as a rate-limited demo and nothing is billed.",
            value="TENSORUST_ROUTER_API_KEY",
            required=False,
        ),
        StrInput(
            name="baseline",
            display_name="Baseline Model",
            info="Router id of the model you would otherwise use, such as openai/gpt-4o. "
            "Default: the most expensive connected model the router knows.",
            advanced=True,
        ),
        FloatInput(
            name="cost_weight",
            display_name="Cost Weight",
            info="How strongly to favor cheaper models (the router's lambda). Empty or 0 uses the router default.",
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for each router request (the model list, then the decision) before "
            "falling back to the first model.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Output", name="output", method="route_and_run"),
        Output(
            display_name="Selected Model",
            name="selected_model",
            method="get_selected_model",
            required_inputs=["output"],
        ),
        Output(
            display_name="Routing Decision",
            name="decision",
            method="get_decision",
            required_inputs=["output"],
        ),
    ]

    def get_selected_model(self) -> str:
        self._route_if_stale()
        return self._selected_model_name or ""

    def get_decision(self) -> Data:
        self._route_if_stale()
        return Data(data=self._decision)

    def _run_id(self) -> str | None:
        """The id of the current graph run, or None outside a graph (a standalone component)."""
        vertex = getattr(self, "_vertex", None)
        graph = getattr(vertex, "graph", None)
        return getattr(graph, "_run_id", None) or None

    def _route_key(self) -> tuple[Any, ...]:
        text = self.input_value.text if isinstance(self.input_value, Message) else self.input_value
        return (self._run_id(), text, self.system_message, tuple(str(get_model_name(m)) for m in self.models or []))

    def _route_if_stale(self) -> None:
        """Route when only Selected Model or Routing Decision is connected, at most once per run and input.

        The key includes the graph run id, so a new run never reuses an earlier run's decision.
        """
        if self._routed_key != self._route_key():
            self._route()

    def route_and_run(self) -> Message:
        self._token_usage = None
        chosen, decision_id = self._route()
        result = self._call_get_chat_result(chosen, self.input_value, self.system_message)
        self._report_usage(decision_id)
        return result

    def _route(self) -> tuple[Any, str | None]:
        """Make this run's routing decision once; the outputs share it."""
        if not self.models:
            msg = "Connect at least one language model."
            raise ValueError(msg)
        self._decision = {}
        chosen, decision_id = self.models[0], None
        try:
            chosen, decision_id = self._choose_model()
        except TensorustAPIError as exc:
            logger.warning(f"Tensorust router unavailable, using the first model: {exc}")
            self._decision = {"routed": False, "reason": str(exc)}
        self._selected_model_name = get_model_name(chosen)
        self._routed_key = self._route_key()
        return chosen, decision_id

    def _choose_model(self) -> tuple[Any, str | None]:
        timeout = float(self.timeout or DEFAULT_TIMEOUT_SECONDS)
        api_key = secret_value(self.api_key)
        catalog = tensorust_request("GET", f"{ROUTER_BASE_URL}/v1/models", timeout=timeout)
        aliases = model_aliases(catalog)
        candidates: dict[str, Any] = {}
        for model in self.models:
            model_id = aliases.get(str(get_model_name(model)).lower())
            if model_id and model_id not in candidates:
                candidates[model_id] = model
        if len(candidates) < MIN_CANDIDATES:
            self._decision = {
                "routed": False,
                "reason": "Fewer than two connected models are known to the router; the first model answers.",
                "known_models": sorted(candidates),
            }
            return self.models[0], None

        messages = routing_messages(self.input_value, self.system_message)
        if not messages:
            self._decision = {"routed": False, "reason": "The input has no text to route on; the first model answers."}
            return self.models[0], None
        baseline = (self.baseline or "").strip() or max(candidates, key=lambda m: list_price(catalog, m))
        payload: dict[str, Any] = {
            "messages": messages,
            "models": list(candidates),
            "baseline": baseline,
        }
        if self.cost_weight:
            payload["lambda"] = float(self.cost_weight)
        body = tensorust_request(
            "POST", f"{ROUTER_BASE_URL}/v1/route", timeout=timeout, payload=payload, headers=router_headers(api_key)
        )
        chosen_id = body.get("model")
        self._decision = {"routed": chosen_id in candidates, **body}
        if chosen_id not in candidates:
            return self.models[0], None
        return candidates[chosen_id], (body.get("decision_id") if api_key else None)

    def _report_usage(self, decision_id: str | None) -> None:
        """Send the routed call's token counts so the saving is measured. Never fails the flow."""
        usage = getattr(self, "_token_usage", None)
        if not decision_id or usage is None:
            return
        payload = {
            "decision_id": decision_id,
            "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
            "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
        }
        try:
            body = tensorust_request(
                "POST",
                f"{ROUTER_BASE_URL}/v1/usage",
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                payload=payload,
                headers=router_headers(secret_value(self.api_key)),
            )
            self._decision = {**self._decision, "usage": body}
        except TensorustAPIError as exc:
            logger.warning(f"Could not report Tensorust router usage: {exc}")

    def _call_get_chat_result(self, chosen_model, input_value, system_message):
        return get_chat_result(
            runnable=chosen_model,
            input_value=input_value,
            system_message=system_message,
            config={
                "display_name": self.display_name,
                "get_project_name": self.get_project_name,
                "get_langchain_callbacks": self.get_langchain_callbacks,
            },
            token_usage_callback=lambda msg: setattr(
                self, "_token_usage", accumulate_usage(self._token_usage, extract_usage_from_message(msg))
            ),
        )
