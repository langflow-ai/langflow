"""Check calls against the real signature of a third-party callable.

Shared by the strict-mock guard (runtime calls to unspecced mocks) and the component
health test (keyword arguments written in component source).
"""

from __future__ import annotations

import inspect
import sys
from collections.abc import Callable, Iterable
from typing import Any

from pydantic import AliasChoices, AliasPath, BaseModel

CallChecker = Callable[[tuple[Any, ...], dict[str, Any]], "str | None"]

_FIRST_PARTY_ROOTS = frozenset({"lfx", "langflow", "tests", "_lfx_ext", "conftest", "pytest", "_pytest", "pluggy"})
_EXTRA_KWARGS_FIELD = "model_kwargs"
_EXTRA_KWARGS_VALIDATOR = "build_extra"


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


def _is_pydantic_model(obj: object) -> bool:
    return inspect.isclass(obj) and issubclass(obj, BaseModel)


def _pydantic_accepted_names(model: type[BaseModel]) -> set[str] | None:
    """Keyword names ``model`` keeps, or None when it passes unknown kwargs through."""
    if model.model_config.get("extra") == "allow":
        return None
    if _EXTRA_KWARGS_FIELD in model.model_fields or hasattr(model, _EXTRA_KWARGS_VALIDATOR):
        return None
    config = model.model_config
    # pydantic only accepts the field name of an aliased field when the model opts in, or when a
    # mode="before" validator may remap it (VertexAIEmbeddings turns model_name into model).
    # shortcut: any before-validator counts as a remap; inspect its body if real drops slip through.
    has_before_validator = any(
        decorator.info.mode == "before" for decorator in model.__pydantic_decorators__.model_validators.values()
    )
    is_name_accepted = bool(config.get("populate_by_name") or config.get("validate_by_name") or has_before_validator)
    names: set[str] = set()
    for field_name, field in model.model_fields.items():
        if field.validation_alias is None or is_name_accepted:
            names.add(field_name)
        if field.alias:
            names.add(field.alias)
        aliases = field.validation_alias
        choices = aliases.choices if isinstance(aliases, AliasChoices) else [aliases]
        for choice in choices:
            if isinstance(choice, str):
                names.add(choice)
            elif isinstance(choice, AliasPath) and isinstance(choice.path[0], str):
                names.add(choice.path[0])
    init_params = inspect.signature(model.__init__).parameters.values()
    names.update(p.name for p in init_params if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY))
    return names


def _signature_of(target: object, *, drop_first: bool) -> inspect.Signature | None:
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


def find_rejected_kwargs(target: object, names: Iterable[str]) -> list[str]:
    """Return the keyword names ``target`` would reject or silently drop."""
    names = list(names)
    if _is_pydantic_model(target):
        accepted = _pydantic_accepted_names(target)
        return [] if accepted is None else [n for n in names if n not in accepted]
    signature = _signature_of(target, drop_first=False)
    if signature is None:
        return []
    params = signature.parameters.values()
    if any(p.kind is p.VAR_KEYWORD for p in params):
        return []
    keywords = {p.name for p in params if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}
    return [n for n in names if n not in keywords]


def build_call_checker(target: object, *, drop_first: bool) -> CallChecker | None:
    """Return a function that explains why a call would fail on ``target``, or None if unknowable."""
    if _is_pydantic_model(target):

        def check_model_call(_args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
            dropped = find_rejected_kwargs(target, kwargs)
            return _describe_dropped(target, dropped) if dropped else None

        return check_model_call

    signature = _signature_of(target, drop_first=drop_first)
    if signature is None:
        return None

    def check_call(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
        try:
            signature.bind(*args, **kwargs)
        except TypeError as exc:
            return f"real signature {signature} rejects the call: {exc}"
        return None

    return check_call
