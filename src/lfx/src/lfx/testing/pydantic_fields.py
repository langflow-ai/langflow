"""Find which keyword arguments a pydantic model keeps, drops or requires."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any, TypeGuard

from pydantic import AliasChoices, AliasPath, BaseModel

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from pydantic.fields import FieldInfo

_EXTRA_KWARGS_VALIDATORS = frozenset({"build_extra", "build_model_kwargs"})


def is_pydantic_model(obj: object) -> TypeGuard[type[BaseModel]]:
    return inspect.isclass(obj) and issubclass(obj, BaseModel)


def _is_generic_forwarder(init: Callable[..., Any]) -> bool:
    """True when ``__init__`` names no parameter after ``self`` (only ``*args``/``**kwargs``).

    Covers langchain's ``Serializable.__init__(self, *args, **kwargs)``, its deprecation wrapper
    ``(self, /, **data)`` and ``__init__(self, **kwargs)`` overrides that hand everything to pydantic.
    """
    kinds = [p.kind for p in inspect.signature(init).parameters.values()][1:]
    return all(kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD) for kind in kinds)


def find_custom_inits(model: type[BaseModel]) -> list[Any]:
    """``__init__``s in ``model``'s MRO that do real work, most derived first (not BaseModel's, not forwarders)."""
    inits = (vars(klass)["__init__"] for klass in model.__mro__ if "__init__" in vars(klass))
    return [init for init in inits if init is not BaseModel.__init__ and not _is_generic_forwarder(init)]


def _has_before_validator(model: type[BaseModel]) -> bool:
    return any(decorator.info.mode == "before" for decorator in model.__pydantic_decorators__.model_validators.values())


def _passes_extras_through(model: type[BaseModel]) -> bool:
    """True when ``model`` keeps unknown kwargs instead of dropping them."""
    # A model_kwargs field alone does not keep extras (HuggingFaceEmbeddings forbids them); these validators move
    # them in before extra="forbid" is checked (OpenAIEmbeddings), so they win over forbid.
    # shortcut: matches the langchain validator names, not their behavior; add a name if a real router is flagged.
    if any(
        name in _EXTRA_KWARGS_VALIDATORS and decorator.info.mode == "before"
        for name, decorator in model.__pydantic_decorators__.model_validators.items()
    ):
        return True
    extra = model.model_config.get("extra")
    if extra in ("allow", "forbid"):
        return extra == "allow"
    # An __init__ naming its own parameters before **kwargs (Xinference) may keep extras; a forwarder does not.
    # shortcut: such an __init__ counts as keeping extras without reading its body; one that drops them is missed.
    return any(
        any(p.kind is p.VAR_KEYWORD for p in inspect.signature(init).parameters.values())
        for init in find_custom_inits(model)
    )


def _field_input_names(field_name: str, field: FieldInfo, *, is_name_accepted: bool) -> set[str]:
    """Keyword names that set ``field`` when the model is constructed."""
    names: set[str] = set()
    if field.validation_alias is None or is_name_accepted:
        names.add(field_name)
    # pydantic ignores the alias name on input once validation_alias is set.
    if field.alias and field.validation_alias is None:
        names.add(field.alias)
    aliases = field.validation_alias
    choices = aliases.choices if isinstance(aliases, AliasChoices) else [aliases]
    for choice in choices:
        if isinstance(choice, str):
            names.add(choice)
        elif isinstance(choice, AliasPath) and isinstance(choice.path[0], str):
            names.add(choice.path[0])
    return names


def _is_name_accepted(model: type[BaseModel]) -> bool:
    # pydantic only accepts the field name of an aliased field when the model opts in, or when a
    # mode="before" validator may remap it (VertexAIEmbeddings turns model_name into model).
    # shortcut: any before-validator counts as a remap; inspect its body if real drops slip through.
    config = model.model_config
    return bool(config.get("populate_by_name") or config.get("validate_by_name") or _has_before_validator(model))


def find_accepted_names(model: type[BaseModel]) -> set[str] | None:
    """Keyword names ``model`` keeps, or None when it passes unknown kwargs through."""
    if _passes_extras_through(model):
        return None
    is_name_accepted = _is_name_accepted(model)
    names: set[str] = set()
    for field_name, field in model.model_fields.items():
        names |= _field_input_names(field_name, field, is_name_accepted=is_name_accepted)
    init_params = inspect.signature(model.__init__).parameters.values()
    names.update(p.name for p in init_params if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY))
    return names


def find_missing_required_fields(model: type[BaseModel], names: Iterable[str]) -> list[str]:
    """Return the required fields of ``model`` that none of the keyword ``names`` sets."""
    # shortcut: a before-validator or a custom __init__ may fill required fields, so those models are not checked.
    if _has_before_validator(model) or find_custom_inits(model):
        return []
    given = set(names)
    is_name_accepted = _is_name_accepted(model)
    return [
        field_name
        for field_name, field in model.model_fields.items()
        if field.is_required() and not given & _field_input_names(field_name, field, is_name_accepted=is_name_accepted)
    ]
