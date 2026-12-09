"""Static checks the component health test runs on each component's own class body.

- Dropdown labels: string literals the code compares an input's value against (or keys of
  a mapping indexed by it) must be among that input's options. Cassandra Graph compared
  against "MMR traversal" while the dropdown offered "MMR Traversal" (#16210).
- Keyword arguments: kwargs passed directly to an imported third-party callable must bind
  to its real signature (or pydantic fields/aliases).
- Imports: names a component imports inside its methods must exist in the installed library
  (scrapegraph-py 2.0 removed ``Client``; langchain-astradb 1.0 removed ``AstraDBGraphVectorStore``).
- Models: pydantic models a component's source defines must be complete once the component is
  loaded from code like a flow; Google Serper's ``Any`` annotation left its schema unfinished.
"""

from __future__ import annotations

import ast
import difflib
import functools
import importlib
import importlib.util
import inspect
import sys
from pathlib import Path
from types import FunctionType
from typing import Any

from lfx.testing.call_signatures import find_rejected_kwargs, is_third_party
from pydantic import BaseModel

_SELF_NAMES = frozenset({"self", "cls"})
_MAPPING_GET = "get"
_NEAR_MISS_RATIO = 0.8
_NAMESPACE_ORIGINS = (None, "namespace")
_IMPORT_ERROR_NAMES = frozenset({"ImportError", "ModuleNotFoundError", "Exception", "BaseException"})
# The OS could not load a native library an extension module links to (Linux, macOS, Windows).
_NATIVE_LOAD_ERRORS = ("cannot open shared object file", "Library not loaded", "image not found", "DLL load failed")


@functools.cache
def _parse(path: str) -> ast.Module:
    return ast.parse(Path(path).read_text(encoding="utf-8"), filename=path)


def _class_node(component_cls: type) -> tuple[str, ast.Module, ast.ClassDef] | None:
    try:
        path = inspect.getsourcefile(component_cls)
    except TypeError:
        return None
    if path is None:
        return None
    tree = _parse(path)
    node = next(
        (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == component_cls.__name__),
        None,
    )
    return None if node is None else (path, tree, node)


def _self_attribute(node: ast.AST) -> str | None:
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self":
        return node.attr
    return None


def _string_literals(node: ast.AST) -> list[str] | None:
    elements = node.elts if isinstance(node, ast.Tuple | ast.List | ast.Set) else [node]
    if all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in elements):
        return [e.value for e in elements]
    return None


def _compared_literals(node: ast.Compare, list_fields: set[str]) -> list[tuple[str, list[str]]]:
    """(field, literals) pairs for ``self.f == "x"``, ``self.f in ("x", "y")`` and ``"x" in self.f`` (lists)."""
    found = []
    operands = [node.left, *node.comparators]
    for op, left, right in zip(node.ops, operands, operands[1:], strict=False):
        if isinstance(op, ast.Eq | ast.NotEq):
            for field_node, literal_node in ((left, right), (right, left)):
                field, literals = _self_attribute(field_node), _string_literals(literal_node)
                if field and literals and isinstance(literal_node, ast.Constant):
                    found.append((field, literals))
        elif isinstance(op, ast.In | ast.NotIn):
            field, literals = _self_attribute(left), _string_literals(right)
            if field and literals and not isinstance(right, ast.Constant):
                found.append((field, literals))
            field, literals = _self_attribute(right), _string_literals(left)
            if field in list_fields and literals:
                found.append((field, literals))
    return found


def _match_literals(node: ast.Match) -> list[tuple[str, list[str]]]:
    field = _self_attribute(node.subject)
    if not field:
        return []
    literals = []
    for case in node.cases:
        patterns = case.pattern.patterns if isinstance(case.pattern, ast.MatchOr) else [case.pattern]
        literals += [
            p.value.value
            for p in patterns
            if isinstance(p, ast.MatchValue) and isinstance(p.value, ast.Constant) and isinstance(p.value.value, str)
        ]
    return [(field, literals)]


def _lookup_mapping(node: ast.AST, component_cls: type) -> dict[Any, Any] | None:
    if isinstance(node, ast.Name):
        value = vars(sys.modules[component_cls.__module__]).get(node.id)
    elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        owner = node.value.id
        is_own_class = owner in _SELF_NAMES or owner == component_cls.__name__
        value = getattr(component_cls, node.attr, None) if is_own_class else None
    else:
        return None
    return value if isinstance(value, dict) else None


def _indexed_mapping(node: ast.AST, component_cls: type) -> tuple[str, dict[Any, Any]] | None:
    """(field, mapping) for ``MAPPING[self.f]`` and ``MAPPING.get(self.f, ...)``."""
    if isinstance(node, ast.Subscript):
        field, mapping_node = _self_attribute(node.slice), node.value
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == _MAPPING_GET:
        field = _self_attribute(node.args[0]) if node.args else None
        mapping_node = node.func.value
    else:
        return None
    mapping = _lookup_mapping(mapping_node, component_cls) if field else None
    return None if mapping is None else (field, mapping)


def _static_options(inputs: list[Any]) -> dict[str, set[str]]:
    """Options of dropdown-like inputs whose values are fixed by the component (no custom values, no refresh)."""
    static = {}
    for component_input in inputs:
        options = getattr(component_input, "options", None)
        if not options or not all(isinstance(o, str) for o in options):
            continue
        if getattr(component_input, "combobox", False) or getattr(component_input, "refresh_button", False):
            continue
        static[component_input.name] = set(options)
    return static


def _near_misses(unknown_keys: set[str], keyless_options: set[str]) -> list[str]:
    folded = [option.casefold() for option in keyless_options]
    return sorted(
        key for key in unknown_keys if difflib.get_close_matches(key.casefold(), folded, n=1, cutoff=_NEAR_MISS_RATIO)
    )


def find_label_mismatches(component_cls: type, inputs: list[Any]) -> list[str]:
    """Literals compared against a dropdown's value (or mapping keys indexed by it) that are not its options."""
    options = _static_options(inputs)
    located = _class_node(component_cls) if options else None
    if located is None:
        return []
    path, _, class_node = located
    list_fields = {i.name for i in inputs if getattr(i, "is_list", False)}
    problems = []
    for node in ast.walk(class_node):
        if isinstance(node, ast.Compare):
            pairs = _compared_literals(node, list_fields)
        elif isinstance(node, ast.Match):
            pairs = _match_literals(node)
        else:
            pairs = []
        for field, literals in pairs:
            unknown = sorted({lit for lit in literals if lit} - options.get(field, set(literals)))
            if unknown:
                known = sorted(options[field])
                problems.append(f"{path}:{node.lineno}: self.{field} compared with {unknown}, not in options {known}")
        indexed = _indexed_mapping(node, component_cls)
        if indexed and indexed[0] in options:
            field, mapping = indexed
            keys = {k for k in mapping if isinstance(k, str)}
            # Shared mappings and fallthrough options are normal; a key that nearly matches a keyless option is not.
            near_misses = _near_misses(keys - options[field], options[field] - keys)
            if near_misses:
                problems.append(
                    f"{path}:{node.lineno}: mapping indexed by self.{field} uses keys {near_misses} "
                    f"that do not match its options {sorted(options[field])}"
                )
    return problems


def _imported_names(tree: ast.Module) -> dict[str, tuple[str, str | None]]:
    """Local name -> (module, attribute) for every import statement in the file, including function-level ones."""
    names: dict[str, tuple[str, str | None]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                names[alias.asname or alias.name] = (node.module, alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    names[alias.asname] = (alias.name, None)
                else:
                    root = alias.name.split(".", 1)[0]
                    names[root] = (root, None)
    return names


def _resolve_imported_callable(func: ast.AST, imports: dict[str, tuple[str, str | None]]) -> object | None:
    chain = []
    while isinstance(func, ast.Attribute):
        chain.insert(0, func.attr)
        func = func.value
    if not isinstance(func, ast.Name) or func.id not in imports:
        return None
    module_name, attribute = imports[func.id]
    try:
        target = importlib.import_module(module_name)
        for name in [attribute, *chain] if attribute else chain:
            target = getattr(target, name)
    except (ImportError, AttributeError):
        # An optional dependency the component imports lazily is absent: nothing to check against.
        return None
    return target if callable(target) else None


def find_rejected_component_kwargs(component_cls: type) -> list[str]:
    """Keyword arguments the component passes to an imported third-party callable that it does not accept."""
    located = _class_node(component_cls)
    if located is None:
        return []
    path, tree, class_node = located
    imports = _imported_names(tree)
    problems = []
    for node in ast.walk(class_node):
        if not isinstance(node, ast.Call):
            continue
        names = [kw.arg for kw in node.keywords if kw.arg is not None]
        target = _resolve_imported_callable(node.func, imports) if names else None
        if target is None or not is_third_party(target):
            continue
        rejected = find_rejected_kwargs(target, names)
        if rejected:
            problems.append(f"{path}:{node.lineno}: {ast.unparse(node.func)}() does not accept kwargs {rejected}")
    return problems


def is_missing_dependency(exc: ImportError) -> bool:
    """True when an optional package is not installed, False when an installed one lacks a module or name."""
    if not exc.name or any(marker in str(exc) for marker in _NATIVE_LOAD_ERRORS):
        return True
    if not isinstance(exc, ModuleNotFoundError):
        return False
    parts = exc.name.split(".")
    installed_parent = None
    for depth in range(1, len(parts)):
        try:
            spec = importlib.util.find_spec(".".join(parts[:depth]))
        except ImportError:
            break
        if spec is None:
            break
        installed_parent = spec
    # A namespace parent (google.cloud) only means another distribution is not installed.
    return installed_parent is None or installed_parent.origin in _NAMESPACE_ORIGINS


def _missing_import(module_name: str, attribute: str | None) -> str | None:
    try:
        module = importlib.import_module(module_name)
        if attribute is not None and not hasattr(module, attribute):
            importlib.import_module(f"{module_name}.{attribute}")
    except ImportError as exc:
        if is_missing_dependency(exc):
            return None
        name = f"{attribute} from {module_name}" if attribute else module_name
        return f"cannot import {name}: the installed library no longer provides it ({exc})"
    return None


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    caught = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(isinstance(c, ast.Name) and c.id in _IMPORT_ERROR_NAMES for c in caught if c is not None)


def _imports_with_fallback(class_node: ast.ClassDef) -> set[int]:
    """Imports inside ``try`` blocks whose ImportError handler falls back instead of raising."""
    guarded: set[int] = set()
    for node in ast.walk(class_node):
        if not isinstance(node, ast.Try):
            continue
        handlers = [h for h in node.handlers if h.type is None or _catches_import_error(h)]
        if any(not any(isinstance(n, ast.Raise) for n in ast.walk(h)) for h in handlers):
            guarded.update(
                id(n) for stmt in node.body for n in ast.walk(stmt) if isinstance(n, ast.Import | ast.ImportFrom)
            )
    return guarded


def find_missing_imports(component_cls: type) -> list[str]:
    """Imports inside the component's methods that its installed libraries no longer provide."""
    located = _class_node(component_cls)
    if located is None:
        return []
    path, _, class_node = located
    with_fallback = _imports_with_fallback(class_node)
    problems = []
    for node in ast.walk(class_node):
        if id(node) in with_fallback:
            continue
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            targets = [(node.module, alias.name) for alias in node.names]
        elif isinstance(node, ast.Import):
            targets = [(alias.name, None) for alias in node.names]
        else:
            continue
        problems.extend(
            f"{path}:{node.lineno}: {problem}"
            for module_name, attribute in targets
            if (problem := _missing_import(module_name, attribute))
        )
    return problems


def find_incomplete_models(component_cls: type) -> list[str]:
    """Pydantic models defined by the component's own source (top level or nested) that are not fully defined."""
    # Methods compiled from the source share its globals; that is where its module-level models live.
    namespace = next((f.__globals__ for f in vars(component_cls).values() if isinstance(f, FunctionType)), {})
    pending = [component_cls, *namespace.values()]
    seen: set[int] = set()
    problems = []
    while pending:
        value = pending.pop()
        if not isinstance(value, type) or id(value) in seen or value.__module__ != component_cls.__module__:
            continue
        seen.add(id(value))
        pending.extend(vars(value).values())
        if issubclass(value, BaseModel) and not value.__pydantic_complete__:
            problems.append(
                f"{component_cls.__name__}: pydantic model {value.__qualname__} is not fully defined "
                "when loaded from code and will fail on first validation"
            )
    return sorted(problems)
