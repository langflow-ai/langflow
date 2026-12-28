import ast
import contextlib
import copy
import importlib
import importlib.util
import sys
import warnings
from functools import lru_cache
from types import FunctionType, ModuleType
from typing import Optional, Union

from langchain_core._api.deprecation import LangChainDeprecationWarning
from pydantic import BaseModel, ValidationError

from lfx.custom.annotation_validation import (
    UnsafeReturnAnnotationError,
    register_compiled_class_method_returns,
    snapshot_trusted_class_method_returns,
    validate_source_return_annotations,
)
from lfx.field_typing.constants import CUSTOM_COMPONENT_SUPPORTED_TYPES, DEFAULT_IMPORT_STRING
from lfx.log.logger import logger

_LANGFLOW_IS_INSTALLED = False
_VECTOR_STORE_CONNECTION_MODULE = "lfx.base.vectorstores.vector_store_connection_decorator"

with contextlib.suppress(ImportError):
    import langflow  # noqa: F401

    _LANGFLOW_IS_INSTALLED = True


def add_type_ignores() -> None:
    if not hasattr(ast, "TypeIgnore"):

        class TypeIgnore(ast.AST):
            _fields = ()

        ast.TypeIgnore = TypeIgnore  # type: ignore[assignment, misc]


def validate_code(code):
    # Initialize the errors dictionary
    errors = {"imports": {"errors": []}, "function": {"errors": []}}

    # Parse the code string into an abstract syntax tree (AST)
    try:
        tree = ast.parse(code)
    except Exception as e:  # noqa: BLE001
        if hasattr(logger, "opt"):
            logger.debug("Error parsing code", exc_info=True)
        else:
            logger.debug("Error parsing code")
        errors["function"]["errors"].append(str(e))
        return errors

    # Add a dummy type_ignores field to the AST
    add_type_ignores()
    tree.type_ignores = []

    # Check the import statements WITHOUT importing them.
    #
    # Security (H1-3992099): this previously called importlib.import_module()
    # on every import, which executes the module's top-level code during
    # "validation". Combined with any file-write primitive, an attacker can
    # plant a module on a writable sys.path entry and have it executed here.
    # find_spec() only locates the module; it never executes it. Only the
    # top-level package is resolved, because find_spec() on a dotted name
    # imports (executes) its parent packages.
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                try:
                    if importlib.util.find_spec(alias.name.split(".")[0]) is None:
                        errors["imports"]["errors"].append(f"No module named '{alias.name}'")
                except (ImportError, AttributeError, ValueError) as e:
                    errors["imports"]["errors"].append(str(e))

    # Validate each function definition WITHOUT executing it.
    #
    # Security (GHSA-2wcq-pvw2-xh7v): this endpoint only
    # *validates* code, but it previously compiled and exec()'d every function
    # definition. Executing a function definition evaluates its decorators and
    # default-argument expressions at definition time, so a payload such as
    #     def f(x=__import__("os").system("...")): ...
    # achieves arbitrary code execution during "validation" — the function never
    # has to be called. Compile only, to surface syntax/compile errors; never
    # exec untrusted code on the validation path.
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            try:
                compile(ast.Module(body=[node], type_ignores=[]), "<string>", "exec")
            except Exception as e:  # noqa: BLE001
                logger.debug("Error compiling function code", exc_info=True)
                errors["function"]["errors"].append(str(e))

    # Return the errors dictionary
    return errors


def eval_function(function_string: str):
    # Create an empty dictionary to serve as a separate namespace
    namespace: dict = {}

    # Execute the code string in the new namespace
    exec(function_string, namespace)
    function_object = next(
        (
            obj
            for name, obj in namespace.items()
            if isinstance(obj, FunctionType) and obj.__code__.co_filename == "<string>"
        ),
        None,
    )
    if function_object is None:
        msg = "Function string does not contain a function"
        raise ValueError(msg)
    return function_object


def execute_function(code, function_name, *args, **kwargs):
    add_type_ignores()

    module = ast.parse(code)
    exec_globals = globals().copy()

    for node in module.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                try:
                    imported = importlib.import_module(alias.name)
                    if alias.asname:
                        variable_name = alias.asname
                        exec_globals[variable_name] = imported
                    else:
                        variable_name = alias.name.split(".")[0]
                        exec_globals[variable_name] = sys.modules.get(variable_name, imported)
                except ModuleNotFoundError as e:
                    msg = f"Module {alias.name} not found. Please install it and try again."
                    raise ModuleNotFoundError(msg) from e

    function_code = next(
        node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == function_name
    )
    function_code.parent = None
    code_obj = compile(ast.Module(body=[function_code], type_ignores=[]), "<string>", "exec")
    exec_locals = dict(locals())
    try:
        exec(code_obj, exec_globals, exec_locals)
    except Exception as exc:
        msg = "Function string does not contain a function"
        raise ValueError(msg) from exc

    # Add the function to the exec_globals dictionary
    exec_globals[function_name] = exec_locals[function_name]

    return exec_globals[function_name](*args, **kwargs)


def create_function(code, function_name):
    if not hasattr(ast, "TypeIgnore"):

        class TypeIgnore(ast.AST):
            _fields = ()

        ast.TypeIgnore = TypeIgnore

    module = ast.parse(code)
    exec_globals = globals().copy()

    for node in module.body:
        if isinstance(node, ast.Import | ast.ImportFrom):
            for alias in node.names:
                try:
                    if isinstance(node, ast.ImportFrom):
                        module_name = node.module
                        exec_globals[alias.asname or alias.name] = getattr(
                            importlib.import_module(module_name), alias.name
                        )
                    else:
                        module_name = alias.name
                        imported = importlib.import_module(module_name)
                        if alias.asname:
                            exec_globals[alias.asname] = imported
                        else:
                            top_level = module_name.split(".")[0]
                            exec_globals[top_level] = sys.modules.get(top_level, imported)
                except ModuleNotFoundError as e:
                    msg = f"Module {alias.name} not found. Please install it and try again."
                    raise ModuleNotFoundError(msg) from e

    function_code = next(
        node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == function_name
    )
    function_code.parent = None
    code_obj = compile(ast.Module(body=[function_code], type_ignores=[]), "<string>", "exec")
    exec_locals = dict(locals())
    with contextlib.suppress(Exception):
        exec(code_obj, exec_globals, exec_locals)
    exec_globals[function_name] = exec_locals[function_name]

    # Return a function that imports necessary modules and calls the target function
    def wrapped_function(*args, **kwargs):
        for module_name, module in exec_globals.items():
            if isinstance(module, type(importlib)):
                globals()[module_name] = module

        return exec_globals[function_name](*args, **kwargs)

    return wrapped_function


def _trusted_vector_store_decorator_alias(module: ast.Module, class_name: str) -> str | None:
    """Recognize an unshadowed canonical vector-store decorator import."""
    class_node = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    if len(class_node.decorator_list) != 1 or not isinstance(class_node.decorator_list[0], ast.Name):
        return None

    decorator_name = class_node.decorator_list[0].id
    approved_import = None
    for node in module.body:
        if not isinstance(node, ast.ImportFrom) or node.level != 0 or node.module != _VECTOR_STORE_CONNECTION_MODULE:
            continue
        for imported in node.names:
            if imported.name == "vector_store_connection" and (imported.asname or imported.name) == decorator_name:
                if approved_import is not None:
                    msg = f"Trusted vector-store decorator alias '{decorator_name}' is bound more than once."
                    raise UnsafeReturnAnnotationError(msg)
                approved_import = imported
    if approved_import is None:
        return None

    for node in ast.walk(module):
        if node is approved_import:
            continue
        if isinstance(node, ast.Name) and node.id == decorator_name and isinstance(node.ctx, ast.Store | ast.Del):
            break
        if isinstance(node, ast.arg) and node.arg == decorator_name:
            break
        if isinstance(node, ast.alias):
            bound_name = node.asname or node.name.split(".", 1)[0]
            if node.name == "*" or bound_name == decorator_name:
                break
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) and node.name == decorator_name:
            break
        if isinstance(node, ast.ExceptHandler) and node.name == decorator_name:
            break
        if isinstance(node, ast.MatchAs | ast.MatchStar) and node.name == decorator_name:
            break
        if isinstance(node, ast.MatchMapping) and node.rest == decorator_name:
            break
    else:
        return decorator_name

    msg = f"Trusted vector-store decorator alias '{decorator_name}' is shadowed or rebound."
    raise UnsafeReturnAnnotationError(msg)


def _future_annotations_import() -> ast.ImportFrom:
    """Build a located ``from __future__ import annotations`` for the top of a parsed module."""
    location = {"lineno": 1, "col_offset": 0, "end_lineno": 1, "end_col_offset": 0}
    return ast.ImportFrom(
        module="__future__",
        names=[ast.alias(name="annotations", **location)],
        level=0,
        **location,
    )


def _rebuild_source_defined_models(exec_globals: dict) -> None:
    """Resolve the deferred annotations of pydantic models defined by component source.

    Exec'd classes report this module as ``__module__``, so pydantic resolves their string
    annotations (create_class enables PEP 563) here instead of in ``exec_globals`` and the
    models stay "not fully defined". This covers module-level models and models nested in classes.
    """
    module_name = exec_globals.get("__name__")
    if module_name is None:
        return
    pending = list(exec_globals.values())
    seen: set[int] = set()
    while pending:
        value = pending.pop()
        if not issubclass(type(value), type) or id(value) in seen or value.__module__ != module_name:
            continue
        seen.add(id(value))
        pending.extend(type.__getattribute__(value, "__dict__").values())
        if issubclass(value, BaseModel):
            value.model_rebuild(raise_errors=False, _types_namespace=exec_globals)


def create_class(code, class_name):
    """Dynamically create a class from a string of code and a specified class name.

    Args:
        code: String containing the Python code defining the class
        class_name: Name of the class to be created

    Returns:
         A function that, when called, returns an instance of the created class

    Raises:
        ValueError: If the code contains syntax errors or the class definition is invalid
    """
    from langchain_core.vectorstores import VectorStore

    from lfx.io import Output

    vector_store_type = VectorStore
    output_type = Output
    compiled_return_registrar = register_compiled_class_method_returns

    def apply_vector_store_connection(component_class: type) -> type:
        """Apply trusted behavior without component-controlled global lookups."""
        component_class.decorated = True
        if hasattr(component_class, "outputs"):
            component_class.outputs = component_class.outputs.copy()
            if "vectorstoreconnection" not in [output.name for output in component_class.outputs]:
                component_class.outputs.append(
                    output_type(
                        display_name="Vector Store Connection",
                        hidden=False,
                        name="vectorstoreconnection",
                        method="as_vector_store",
                        group_outputs=False,
                    )
                )

        def as_vector_store(self) -> vector_store_type:
            return self.build_vector_store()

        component_class.as_vector_store = as_vector_store
        return component_class

    if not hasattr(ast, "TypeIgnore"):
        ast.TypeIgnore = create_type_ignore_class()

    code = code.replace("from langflow import CustomComponent", "from langflow.custom import CustomComponent")
    code = code.replace(
        "from langflow.interface.custom.custom_component import CustomComponent",
        "from langflow.custom import CustomComponent",
    )

    code = DEFAULT_IMPORT_STRING + "\n" + code
    try:
        module = ast.parse(code)
        # Return annotations are evaluated by Python during class creation and
        # later by typing.get_type_hints. Reject active syntax before imports,
        # compilation, or component construction can execute it. The result
        # depends only on the source text, so it is computed once per source.
        validate_source_return_annotations(code, module)
        if not any(
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
            for node in module.body
        ):
            # Only the inserted nodes lack positions; give them the ones
            # ast.fix_missing_locations would (line 1, column 0) instead of
            # walking the whole tree.
            module.body.insert(0, _future_annotations_import())
        trusted_vector_store_alias = _trusted_vector_store_decorator_alias(module, class_name)
        runtime_module = copy.deepcopy(module) if trusted_vector_store_alias is not None else module
        if trusted_vector_store_alias is not None:
            runtime_class_code = extract_class_code(runtime_module, class_name)
            runtime_class_code.decorator_list = []
        trusted_method_returns = {}
        source_class_bindings = {}
        exec_globals = prepare_global_scope(
            runtime_module,
            trusted_method_returns=trusted_method_returns,
            source_class_bindings=source_class_bindings,
        )

        future_imports = [n for n in runtime_module.body if isinstance(n, ast.ImportFrom) and n.module == "__future__"]
        class_code = extract_class_code(module, class_name)
        runtime_class_code = extract_class_code(runtime_module, class_name)
        compiled_class = compile_class_code(runtime_class_code, future_imports)
        preexisting_class_ids = frozenset(id(value) for value in exec_globals.values() if issubclass(type(value), type))
        component_class = build_class_constructor(compiled_class, exec_globals, class_name)
        if trusted_vector_store_alias is not None:
            component_class = apply_vector_store_connection(component_class)
            exec_globals[class_name] = component_class
        _rebuild_source_defined_models(exec_globals)
        try:
            component_mro = type.__getattribute__(component_class, "__mro__")
        except (AttributeError, TypeError):
            component_mro = ()
        for source_node in (node for node in runtime_module.body if isinstance(node, ast.ClassDef)):
            source_base = source_class_bindings.get(id(source_node))
            if source_base is None or not any(source_base is base for base in component_mro[1:]):
                continue
            if source_node.decorator_list or type(source_base) is not type:
                continue
            compiled_return_registrar(
                source_base,
                source_node,
                globalns=exec_globals,
                preexisting_class_ids=preexisting_class_ids,
                trusted_method_returns=trusted_method_returns,
                allow_preexisting_class=True,
                infer_decorated_methods=False,
            )
        compiled_return_registrar(
            component_class,
            class_code,
            globalns=exec_globals,
            preexisting_class_ids=preexisting_class_ids,
            trusted_method_returns=trusted_method_returns,
            trusted_vector_store_applied=trusted_vector_store_alias is not None,
            trusted_vector_store_output=vector_store_type,
        )

    except SyntaxError as e:
        msg = f"Syntax error in code: {e!s}"
        raise ValueError(msg) from e
    except NameError as e:
        msg = f"Name error (possibly undefined variable): {e!s}"
        raise ValueError(msg) from e
    except ValidationError as e:
        messages = [error["msg"].split(",", 1) for error in e.errors()]
        error_message = "\n".join([message[1] if len(message) > 1 else message[0] for message in messages])
        raise ValueError(error_message) from e
    except UnsafeReturnAnnotationError as e:
        raise ValueError(str(e)) from e
    except Exception as e:
        msg = f"Error creating class. {type(e).__name__}({e!s})."
        raise ValueError(msg) from e
    else:
        return component_class


def create_type_ignore_class():
    """Create a TypeIgnore class for AST module if it doesn't exist.

    Returns:
        TypeIgnore class
    """

    class TypeIgnore(ast.AST):
        _fields = ()

    return TypeIgnore


def _import_module_with_warnings(module_name):
    """Import module with appropriate warning suppression."""
    if "langchain" in module_name:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", LangChainDeprecationWarning)
            return importlib.import_module(module_name)
    else:
        return importlib.import_module(module_name)


def _resolve_attribute(imported_module, module_name, attr_name):
    """Resolve a single attribute from a module, falling back to langchain_classic if needed."""
    try:
        return getattr(imported_module, attr_name)
    except AttributeError:
        pass

    # Try importing as a submodule
    try:
        return importlib.import_module(f"{module_name}.{attr_name}")
    except ModuleNotFoundError:
        pass

    # For langchain modules, try the langchain_classic equivalent
    if module_name.startswith("langchain."):
        classic_module_name = module_name.replace("langchain.", "langchain_classic.", 1)
        classic_module = importlib.import_module(classic_module_name)
        return getattr(classic_module, attr_name)

    msg = f"Cannot import name '{attr_name}' from '{module_name}'"
    raise ImportError(msg)


class _MissingModulePlaceholder:
    """Placeholder for modules unavailable on the current platform (e.g. jq on Windows).

    Allows class creation and update_build_config to succeed. Any attribute
    access raises ModuleNotFoundError so that actual usage at runtime fails
    with a clear error.
    """

    def __init__(self, module_name: str) -> None:
        self._module_name = module_name

    def __getattr__(self, name: str):
        msg = f"No module named '{self._module_name}'"
        raise ModuleNotFoundError(msg)


def _get_module_fallbacks(module_name: str) -> list[str]:
    """Return a list of module names to try, including compatibility fallbacks.

    Handles langflow -> lfx and langchain -> langchain_classic remapping at the
    module level (for entirely removed modules). Attribute-level fallback for
    removed attributes in still-existing modules is handled by _resolve_attribute.

    Both fallbacks only trigger on import failure, so new langchain 1.0 imports
    are never replaced.
    """
    names = [module_name]
    if module_name.startswith("langflow."):
        names.append(module_name.replace("langflow.", "lfx.", 1))
    if module_name.startswith("langchain."):
        names.append(module_name.replace("langchain.", "langchain_classic.", 1))
    return names


def _static_imported_base(node: ast.AST, exec_globals: dict) -> type | None:
    if isinstance(node, ast.Name):
        value = dict.get(exec_globals, node.id)
    elif isinstance(node, ast.Attribute):
        attributes: list[str] = []
        while isinstance(node, ast.Attribute):
            attributes.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return None
        value = dict.get(exec_globals, node.id)
        for attribute in reversed(attributes):
            if not isinstance(value, ModuleType):
                return None
            namespace = ModuleType.__getattribute__(value, "__dict__")
            if type(namespace) is not dict:
                return None
            value = dict.get(namespace, attribute)
    else:
        return None
    return value if issubclass(type(value), type) else None


def _trusted_imported_bases(module: ast.Module, exec_globals: dict) -> list[type]:
    bases: dict[int, type] = {}
    for node in module.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for base_node in node.bases:
            base = _static_imported_base(base_node, exec_globals)
            if base is not None:
                bases[id(base)] = base
    return list(bases.values())


def _has_static_type_metaclass_bases(class_node: ast.ClassDef, exec_globals: dict) -> bool:
    """Return whether a source class must be freshly created by the built-in type metaclass."""
    if class_node.decorator_list or class_node.keywords:
        return False
    return all(
        (base := _static_imported_base(base_node, exec_globals)) is not None and type(base) is type
        for base_node in class_node.bases
    )


def _is_trivial_fallback_statement(node: ast.stmt) -> bool:
    """Statements allowed in an import guard: imports, ``pass`` and ``name = constant/name``."""
    if isinstance(node, ast.Pass | ast.Import):
        return True
    if isinstance(node, ast.ImportFrom):
        # Wildcard imports are not supported by the scope builder; leave such guards unapplied.
        return node.level == 0 and node.module is not None and all(alias.name != "*" for alias in node.names)
    return (
        isinstance(node, ast.Assign)
        and all(isinstance(target, ast.Name) for target in node.targets)
        and isinstance(node.value, ast.Constant | ast.Name)
    )


def _is_plain_exception_reference(node: ast.expr | None) -> bool:
    """``Name`` or a dotted ``a.b.C`` chain ending in a ``Name``; no calls or other expressions."""
    while isinstance(node, ast.Attribute):
        node = node.value
    return isinstance(node, ast.Name)


def _is_guarded_import(node: ast.stmt) -> bool:
    """Whether ``node`` is a top-level ``try/except`` that only guards optional imports.

    ``try: import x`` / ``except ImportError: x = None`` is the standard way to make a
    dependency optional. Such a block is executed so the guarded names (and their
    fallbacks) exist in the component scope. Any other top-level ``try`` is still skipped,
    so this does not widen what runs while the scope is prepared: the body must hold
    imports, and each handler may only import, ``pass`` or bind a name to a constant/name.
    """
    if not isinstance(node, ast.Try) or not node.handlers or node.finalbody:
        return False
    if not any(isinstance(stmt, ast.Import | ast.ImportFrom) for stmt in node.body):
        return False
    if not all(_is_trivial_fallback_statement(stmt) for stmt in [*node.body, *node.orelse]):
        return False
    for handler in node.handlers:
        if handler.type is not None:
            exc_types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
            if not all(_is_plain_exception_reference(exc) for exc in exc_types):
                return False
        if not all(_is_trivial_fallback_statement(stmt) for stmt in handler.body):
            return False
    return True


def _constants_to_bind_with_guards(module: ast.Module) -> set[int]:
    """Ids of ``name = constant`` assignments that run in source order with imports and guards.

    A guard's fallback may read a top-level constant (``optional = fallback_value``), so the
    constants that precede the last guard are bound in source order with the imports instead of
    being deferred. Modules without a guard are unaffected. A constant whose name is already bound
    by an earlier deferred definition stays deferred, so that definition cannot overwrite it.
    """
    body = module.body
    guard_positions = [index for index, node in enumerate(body) if _is_guarded_import(node)]
    if not guard_positions:
        return set()
    deferred_names: set[str] = set()
    early: set[int] = set()
    for node in body[: guard_positions[-1]]:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and all(isinstance(target, ast.Name) for target in node.targets)
            and not {target.id for target in node.targets} & deferred_names
        ):
            early.add(id(node))
        elif isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            deferred_names.add(node.name)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            deferred_names.update(
                name.id for target in targets for name in ast.walk(target) if isinstance(name, ast.Name)
            )
    return early


def prepare_global_scope(module, *, trusted_method_returns=None, source_class_bindings=None):
    """Prepares the global scope with necessary imports from the provided code module.

    Args:
        module: AST parsed module
        trusted_method_returns: Optional destination for server-owned method snapshots
        source_class_bindings: Optional destination for exact classes produced by source ClassDefs

    Returns:
        Dictionary representing the global scope with imported modules

    Raises:
        ModuleNotFoundError: If a module is not found in the code
    """
    exec_globals = globals().copy()
    # Imports, import-only try/except guards, and the ``name = constant`` assignments a guard's
    # fallback may read, all run once in source order, so a later binding of a name wins as it
    # would in Python. Everything else is deferred to ``definitions`` as before.
    import_nodes = []
    future_imports = []
    definitions = []
    early_constants = _constants_to_bind_with_guards(module)
    binding_updates = {}
    deleted_binding = object()

    for node in module.body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            # __future__ imports are compiler directives — collect separately
            future_imports.append(node)
        elif (
            isinstance(node, ast.Import)
            or (isinstance(node, ast.ImportFrom) and node.module is not None)
            or _is_guarded_import(node)
            or id(node) in early_constants
        ):
            import_nodes.append(node)
        elif isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef | ast.Assign | ast.AnnAssign):
            definitions.append(node)

    def _bind_name(name, value):
        exec_globals[name] = value
        bindings[name] = value

    def _bind_import(node, *, allow_placeholder=True):
        for alias in node.names:
            module_name = alias.name

            module_obj = None
            for name in _get_module_fallbacks(module_name):
                try:
                    module_obj = importlib.import_module(name)
                    break
                except ModuleNotFoundError:
                    continue

            if module_obj is None:
                if allow_placeholder and sys.platform == "win32":
                    # Some C-extension packages (e.g. jq) have no Windows
                    # wheels.  Insert a lazy placeholder so that class creation
                    # succeeds and update_build_config can run.  Any real usage
                    # of the module at runtime will raise ModuleNotFoundError.
                    variable_name = alias.asname or module_name.split(".")[0]
                    _bind_name(variable_name, _MissingModulePlaceholder(module_name))
                    logger.debug("Module '%s' unavailable on Windows — inserted placeholder", module_name)
                    continue
                # On other platforms the package should be installable, so
                # raise to surface the real error.
                module_obj = importlib.import_module(module_name)

            # Determine the variable name
            if alias.asname:
                # For aliased imports like "import yfinance as yf", use the imported module directly
                variable_name = alias.asname
                _bind_name(variable_name, module_obj)
            else:
                # For dotted imports like "urllib.request", set the variable to the top-level package.
                # importlib.import_module returns the *leaf* module, but Python's import statement
                # binds the top-level package name. Retrieve it from sys.modules instead.
                variable_name = module_name.split(".")[0]
                _bind_name(variable_name, sys.modules.get(variable_name, module_obj))

    def _bind_import_from(node):
        module_names_to_try = _get_module_fallbacks(node.module)

        success = False
        last_error = None

        for module_name in module_names_to_try:
            try:
                imported_module = _import_module_with_warnings(module_name)
                for alias in node.names:
                    _bind_name(alias.asname or alias.name, _resolve_attribute(imported_module, module_name, alias.name))

                success = True
                break

            except ModuleNotFoundError as e:
                last_error = e
                continue

        if not success:
            # Re-raise the last error to preserve the actual missing module information
            if last_error:
                raise last_error
            msg = f"Module {node.module} not found. Please install it and try again"
            raise ModuleNotFoundError(msg)

    def _run_guard_statements(statements):
        for statement in statements:
            if isinstance(statement, ast.Import):
                # A guard handles a missing module itself, so no Windows placeholder here.
                _bind_import(statement, allow_placeholder=False)
            elif isinstance(statement, ast.ImportFrom):
                _bind_import_from(statement)
            else:
                exec(compile(ast.Module(body=[statement], type_ignores=[]), "<string>", "exec"), exec_globals)
                if isinstance(statement, ast.Assign):
                    for target in statement.targets:
                        bindings[target.id] = exec_globals[target.id]

    def _run_guarded_import(node):
        # Python's try/except semantics, with each import bound exactly like an ordinary
        # top-level import (same module fallbacks and attribute resolution).
        try:
            _run_guard_statements(node.body)
        except BaseException as exc:
            for handler in node.handlers:
                if handler.type is not None:
                    # Validated by _is_guarded_import: plain or dotted names only, no calls.
                    expected = eval(compile(ast.Expression(handler.type), "<string>", "eval"), exec_globals)  # noqa: S307
                    if not isinstance(exc, expected):
                        continue
                if handler.name:
                    _bind_name(handler.name, exc)
                try:
                    _run_guard_statements(handler.body)
                finally:
                    if handler.name:
                        exec_globals.pop(handler.name, None)
                        bindings[handler.name] = deleted_binding
                break
            else:
                raise
        else:
            _run_guard_statements(node.orelse)

    for node in import_nodes:
        bindings = {}
        if isinstance(node, ast.Import):
            _bind_import(node)
        elif isinstance(node, ast.ImportFrom):
            _bind_import_from(node)
        elif isinstance(node, ast.Try):
            # Guards run before the trusted-base snapshot so the names they bind are visible to it.
            # A fallback that reads a name bound only later in the module raises NameError; leave
            # that guard unapplied instead of failing class creation.
            with contextlib.suppress(NameError):
                _run_guarded_import(node)
        else:
            _run_guard_statements([node])
        binding_updates[id(node)] = bindings

    if trusted_method_returns is not None:
        trusted_bases = _trusted_imported_bases(module, exec_globals)
        trusted_method_returns.update(snapshot_trusted_class_method_returns(trusted_bases))

    if definitions:
        if early_constants:
            # Earlier definitions must see the constants bound at their source position.
            # Restore recorded writes without importing modules or running guards twice.
            definition_ids = {id(node) for node in definitions}
            definitions = [node for node in module.body if id(node) in definition_ids or id(node) in binding_updates]
        # Prepend __future__ imports so compiler directives (e.g. PEP 563 annotations) take effect
        if source_class_bindings is None and not early_constants:
            combined_module = ast.Module(body=future_imports + definitions, type_ignores=[])
            compiled_code = compile(combined_module, "<string>", "exec")
            exec(compiled_code, exec_globals)
        else:
            for definition in definitions:
                if id(definition) in binding_updates:
                    for name, value in binding_updates[id(definition)].items():
                        if value is deleted_binding:
                            exec_globals.pop(name, None)
                        else:
                            exec_globals[name] = value
                    continue
                safe_source_class = isinstance(definition, ast.ClassDef) and _has_static_type_metaclass_bases(
                    definition, exec_globals
                )
                preexisting_class_ids = {id(value) for value in exec_globals.values() if issubclass(type(value), type)}
                definition_module = ast.Module(body=[*future_imports, definition], type_ignores=[])
                exec(compile(definition_module, "<string>", "exec"), exec_globals)
                if safe_source_class and source_class_bindings is not None:
                    runtime_class = dict.get(exec_globals, definition.name)
                    if type(runtime_class) is type and id(runtime_class) not in preexisting_class_ids:
                        source_class_bindings[id(definition)] = runtime_class

    return exec_globals


def extract_class_code(module, class_name):
    """Extracts the AST node for the specified class from the module.

    Args:
        module: AST parsed module
        class_name: Name of the class to extract

    Returns:
        AST node of the specified class
    """
    class_code = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == class_name)

    class_code.parent = None
    return class_code


def compile_class_code(class_code, future_imports=None):
    """Compiles the AST node of a class into a code object.

    Args:
        class_code: AST node of the class
        future_imports: Optional list of __future__ ImportFrom nodes to prepend as compiler directives

    Returns:
        Compiled code object of the class
    """
    body = (future_imports or []) + [class_code]
    return compile(ast.Module(body=body, type_ignores=[]), "<string>", "exec")


def build_class_constructor(compiled_class, exec_globals, class_name):
    """Builds a constructor function for the dynamically created class.

    Args:
        compiled_class: Compiled code object of the class
        exec_globals: Global scope with necessary imports
        class_name: Name of the class

    Returns:
         Constructor function for the class
    """
    exec_locals = dict(locals())
    exec(compiled_class, exec_globals, exec_locals)
    exec_globals[class_name] = exec_locals[class_name]

    # Return a function that imports necessary modules and creates an instance of the target class
    def build_custom_class():
        for module_name, module in exec_globals.items():
            if isinstance(module, type(importlib)):
                globals()[module_name] = module

        return exec_globals[class_name]

    return build_custom_class()


# TODO: Remove this function
def get_default_imports(code_string):
    """Returns a dictionary of default imports for the dynamic class constructor."""
    default_imports = {
        "Optional": Optional,
        "List": list,
        "Dict": dict,
        "Union": Union,
    }
    langflow_imports = list(CUSTOM_COMPONENT_SUPPORTED_TYPES.keys())
    necessary_imports = find_names_in_code(code_string, langflow_imports)
    langflow_module = importlib.import_module("lfx.field_typing")
    default_imports.update({name: getattr(langflow_module, name) for name in necessary_imports})

    return default_imports


def find_names_in_code(code, names):
    """Finds if any of the specified names are present in the given code string.

    Args:
        code: The source code as a string.
        names: A list of names to check for in the code.

    Returns:
        A set of names that are found in the code.
    """
    return {name for name in names if name in code}


def extract_function_name(code):
    module = ast.parse(code)
    for node in module.body:
        if isinstance(node, ast.FunctionDef):
            return node.name
    msg = "No function definition found in the code string"
    raise ValueError(msg)


# Keep this small: each cache key retains the full component source string.
@lru_cache(maxsize=128)
def extract_class_name(code: str, class_name: str | None = None) -> str:
    """Extract the name of the Component subclass to build from the code.

    Custom components store their whole containing file as ``code``, so one
    source can define several components. ``class_name`` selects among them;
    without it, or when it names no component in the source, the first
    Component subclass is returned, as before.

    The result depends only on the exact arguments, so it is cached; every
    request otherwise re-parses each component's code. Errors are not cached,
    so invalid source raises on every call.

    Args:
        code (str): The source code to parse
        class_name (str | None): The component class the caller expects

    Returns:
        str: Name of the selected Component subclass

    Raises:
        TypeError: If no Component subclass is found in the code
    """
    try:
        module = ast.parse(code)
    except SyntaxError as e:
        msg = f"Invalid Python code: {e!s}"
        raise ValueError(msg) from e

    first_component: str | None = None
    component_classes: set[str] = set()
    for node in module.body:
        if not isinstance(node, ast.ClassDef):
            continue
        base_names = [base.id for base in node.bases if isinstance(base, ast.Name)]
        # TODO: Build a more robust check for Component inheritance
        if any(pattern in name for name in base_names for pattern in ["Component", "LC"]):
            first_component = first_component or node.name
            component_classes.add(node.name)
        elif any(name in component_classes for name in base_names):
            component_classes.add(node.name)

    if first_component is None:
        msg = f"No Component subclass found in the code string. Code snippet: {code[:100]}"
        raise TypeError(msg)
    if class_name in component_classes:
        return class_name
    return first_component
