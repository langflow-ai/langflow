"""Check calls against the real signature of a third-party callable.

Shared by the strict-mock guard (runtime calls to unspecced mocks) and the component
health test (keyword arguments written in component source).
"""

from __future__ import annotations

import inspect
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from lfx.testing.pydantic_fields import (
    find_accepted_names,
    find_custom_inits,
    find_missing_required_fields,
    is_pydantic_model,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pydantic import BaseModel

CallChecker = Callable[[tuple[Any, ...], dict[str, Any]], "str | None"]

_FIRST_PARTY_ROOTS = frozenset({"lfx", "langflow", "tests", "_lfx_ext", "conftest", "pytest", "_pytest", "pluggy"})


def is_third_party(obj: object) -> bool:
    """Return True when ``obj`` is defined outside Langflow, its bundles, tests and the stdlib."""
    module = getattr(obj, "__module__", None)
    if not isinstance(module, str) or not module:
        return False
    root = module.split(".", 1)[0]
    if root in _FIRST_PARTY_ROOTS or root in sys.stdlib_module_names:
        return False
    return not root.startswith(("lfx_", "langflow_"))


def resolve_patched_original(owner: object, name: str, own_value: object) -> tuple[object, bool]:
    """Return the callable a patch replaced and whether calls to the patch omit ``self``.

    ``own_value`` is what ``owner`` itself held under ``name`` (its ``__dict__`` entry for a
    class, ``None`` when the class inherited it). A plain function found on a class is an
    instance method, so ``patch("pkg.Client.get")`` is called without ``self``.
    """
    if not inspect.isclass(owner):
        return own_value, False
    raw = own_value
    if raw is None:
        raw = next((vars(klass)[name] for klass in owner.__mro__[1:] if name in vars(klass)), None)
    if isinstance(raw, staticmethod):
        return raw.__func__, False
    if isinstance(raw, classmethod):
        return raw.__get__(None, owner), False
    return raw, inspect.isfunction(raw)


def _signature_of(target: Callable[..., Any], *, drop_first: bool) -> inspect.Signature | None:
    try:
        signature = inspect.signature(target)
    except (TypeError, ValueError):
        return None
    if drop_first and signature.parameters:
        signature = signature.replace(parameters=list(signature.parameters.values())[1:])
    return signature


def _describe_dropped(model: type[BaseModel], names: Iterable[str]) -> str:
    extra = model.model_config.get("extra") or "ignore"
    verb = "rejects" if extra == "forbid" else "silently drops"
    return f"pydantic model {model.__qualname__} (extra={extra!r}) {verb} unknown kwargs {sorted(names)}"


def _describe_missing(model: type[BaseModel], names: Iterable[str]) -> str:
    return f"pydantic model {model.__qualname__} requires fields the call omits {sorted(names)}"


def _describe_bind_failure(
    signature: inspect.Signature, args: tuple[Any, ...], kwargs: dict[str, Any], *, partial: bool
) -> str | None:
    try:
        (signature.bind_partial if partial else signature.bind)(*args, **kwargs)
    except TypeError as exc:
        return f"real signature {signature} rejects the call: {exc}"
    return None


def find_rejected_kwargs(target: Callable[..., Any], names: Iterable[str]) -> list[str]:
    """Return the keyword names ``target`` would reject or silently drop."""
    names = list(names)
    if is_pydantic_model(target):
        accepted = find_accepted_names(target)
        return [] if accepted is None else [n for n in names if n not in accepted]
    signature = _signature_of(target, drop_first=False)
    if signature is None:
        return []
    params = signature.parameters.values()
    if any(p.kind is p.VAR_KEYWORD for p in params):
        return []
    keywords = {p.name for p in params if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}
    return [n for n in names if n not in keywords]


def build_call_checker(target: Callable[..., Any], *, drop_first: bool) -> CallChecker | None:
    """Return a function that explains why a call would fail on ``target``, or None if unknowable."""
    signature = _signature_of(target, drop_first=drop_first)
    if is_pydantic_model(target):
        model = target  # a closure does not keep the narrowing of `target`

        def check_model_call(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
            # The class signature copies a forwarder's *args (langchain's Serializable); the first
            # real __init__ decides, and BaseModel.__init__ takes no positional data.
            inits = find_custom_inits(model)
            if inits:
                init_signature = _signature_of(inits[0], drop_first=True)
                problem = (
                    _describe_bind_failure(init_signature, args, kwargs, partial=False) if init_signature else None
                )
                if problem:
                    return problem
            elif args:
                return f"pydantic model {model.__qualname__} takes no positional arguments, got {len(args)}"
            dropped = find_rejected_kwargs(model, kwargs)
            if dropped:
                return _describe_dropped(model, dropped)
            missing = find_missing_required_fields(model, kwargs)
            return _describe_missing(model, missing) if missing else None

        return check_model_call

    if signature is None:
        return None

    def check_call(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
        return _describe_bind_failure(signature, args, kwargs, partial=False)

    return check_call
