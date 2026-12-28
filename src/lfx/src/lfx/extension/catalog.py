"""Non-importing catalog discovery for installed and configured extension bundles.

Standalone entry points such as ``lfx run`` and ``lfx serve`` never populate
``component_cache``. This module builds the minimal component metadata needed by
``build_component_identity_index`` from manifests and AST parsing, so fallback
``component.type`` resolution matches the server catalog without importing
bundle modules or optional provider dependencies.
"""

from __future__ import annotations

import ast
import importlib.util
import logging
import os
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from lfx.constants import BASE_COMPONENTS_PATH
from lfx.extension._paths import SKIP_DIR_NAMES, is_within
from lfx.extension.dev_registry import list_dev_extensions
from lfx.extension.discovery import DEFAULT_SEED_DIR, discover_seed_extensions
from lfx.extension.loader._bundles_root import _resolve_bundle_roots
from lfx.extension.loader._discovery import iter_bundle_python_files, module_name_for
from lfx.extension.loader._orchestrator import _is_marked_component_shim, _resolve_bundle_path
from lfx.extension.loader._plugins import (
    _dedupe_aliased_manifests,
    _distribution_canonical_name,
    _manifest_via_direct_url,
    _pyproject_has_extension_section,
)
from lfx.extension.loader._types import SLOT_EXTRA, SLOT_OFFICIAL
from lfx.extension.manifest import BUNDLE_API_VERSION, BUNDLE_NAME_RE, load_manifest

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger(__name__)

# Matches lfx.extension.loader._detection._BASE_CLASS_NAMES.
_BASE_CLASS_NAMES: frozenset[str] = frozenset({"Component", "CustomComponent", "BaseComponent"})

# Base classes in lfx.base and lfx.custom that inherit from Component without
# ending in Component (for example OpenAIEmbeddingsComponent(LCEmbeddingsModel)
# and NvidiaSystemAssistComponent(ComponentWithCache)).
_KNOWN_COMPONENT_BASE_NAMES: frozenset[str] = frozenset({"LCEmbeddingsModel", "ComponentWithCache"})


def _safe_read_text(dist: importlib_metadata.Distribution, filename: str) -> str | None:
    try:
        return dist.read_text(filename)
    except (OSError, AttributeError):
        return None


def _entry_point_manifest_path(dist: importlib_metadata.Distribution) -> Path | None:
    try:
        eps = dist.entry_points
    except (OSError, AttributeError, TypeError):
        return None
    if eps is None:
        return None

    try:
        selected = list(eps.select(group="langflow.extensions"))
    except AttributeError:
        selected = [ep for ep in eps if getattr(ep, "group", None) == "langflow.extensions"]

    for ep in selected:
        module_name = (getattr(ep, "value", "") or "").split(":", 1)[0].strip()
        if not module_name:
            continue
        try:
            spec = importlib.util.find_spec(module_name)
        except Exception as exc:  # noqa: BLE001 - parent __init__ may raise anything
            logger.debug("Skipping extension entry point %s during catalog lookup: %s", module_name, exc)
            continue
        if spec is None:
            continue

        candidate_dirs: list[Path] = []
        if spec.submodule_search_locations:
            candidate_dirs.extend(Path(loc) for loc in spec.submodule_search_locations)
        elif spec.origin and spec.origin not in {"built-in", "frozen"}:
            candidate_dirs.append(Path(spec.origin).parent)

        for package_dir in candidate_dirs:
            extension_json = package_dir / "extension.json"
            if extension_json.is_file():
                return extension_json
            pyproject = package_dir / "pyproject.toml"
            if pyproject.is_file() and _pyproject_has_extension_section(pyproject):
                return pyproject
    return None


def _fast_distribution_manifest_path(dist: importlib_metadata.Distribution) -> Path | None:
    """Locate an extension manifest without enumerating unrelated dist RECORD files."""
    record = _safe_read_text(dist, "RECORD")
    if record is None or "extension.json" in record or "pyproject.toml" in record:
        files = dist.files
        pyproject_candidate: Path | None = None
        if files is not None:
            for relative in files:
                if not relative.parts:
                    continue
                last = relative.parts[-1]
                if last == "extension.json":
                    try:
                        located = Path(str(dist.locate_file(relative)))
                    except (OSError, ValueError):
                        continue
                    if located.is_file():
                        return located
                elif last == "pyproject.toml" and pyproject_candidate is None:
                    try:
                        located = Path(str(dist.locate_file(relative)))
                    except (OSError, ValueError):
                        continue
                    if located.is_file():
                        pyproject_candidate = located
        if pyproject_candidate is not None and _pyproject_has_extension_section(pyproject_candidate):
            return pyproject_candidate

    ep_text = _safe_read_text(dist, "entry_points.txt")
    if ep_text is None or "langflow.extensions" in ep_text:
        manifest = _entry_point_manifest_path(dist)
        if manifest is not None:
            return manifest

    direct_url_text = _safe_read_text(dist, "direct_url.json")
    if direct_url_text is None or "editable" in direct_url_text:
        return _manifest_via_direct_url(dist)
    return None


def _resolve_installed_manifest_roots(
    distributions: Iterable[importlib_metadata.Distribution] | None = None,
) -> dict[str, Path]:
    iterator = distributions if distributions is not None else importlib_metadata.distributions()
    intermediate: dict[str, list[Path]] = {}
    for dist in iterator:
        manifest_path = _fast_distribution_manifest_path(dist)
        if manifest_path is None:
            continue
        canonical = _distribution_canonical_name(dist)
        if canonical is None:
            continue
        intermediate.setdefault(canonical, []).append(manifest_path)

    resolved: dict[str, Path] = {}
    for canonical, manifests in intermediate.items():
        unique = _dedupe_aliased_manifests(sorted(manifests, key=str))
        resolved[canonical] = unique[0].parent
    return resolved


def _extract_string_class_attr(node: ast.ClassDef, attr_name: str) -> str | None:
    value: str | None = None
    for item in node.body:
        if isinstance(item, ast.Assign):
            if (
                any(isinstance(target, ast.Name) and target.id == attr_name for target in item.targets)
                and isinstance(item.value, ast.Constant)
                and isinstance(item.value.value, str)
                and item.value.value
            ):
                value = item.value.value
        elif (
            isinstance(item, ast.AnnAssign)
            and isinstance(item.target, ast.Name)
            and item.target.id == attr_name
            and isinstance(item.value, ast.Constant)
            and isinstance(item.value.value, str)
            and item.value.value
        ):
            value = item.value.value
    return value


def _extract_base_names(node: ast.ClassDef) -> list[str]:
    names: list[str] = []
    for base in node.bases:
        if isinstance(base, ast.Name):
            names.append(base.id)
        elif isinstance(base, ast.Attribute):
            names.append(base.attr)
    return names


def _scan_bundle_component_entries(
    bundle_root: Path,
    bundle_name: str,
    slot: Literal["official", "extra"],
) -> dict[str, dict[str, Any]]:
    file_classes: list[tuple[str, str | None, str | None, str]] = []
    bundle_bases: dict[str, set[str]] = {}

    for file_path in iter_bundle_python_files(bundle_root):
        try:
            source = file_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(file_path))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        mod_name = module_name_for(file_path, bundle_root, bundle_name, slot)
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            bundle_bases.setdefault(node.name, set()).update(_extract_base_names(node))
            file_classes.append(
                (
                    node.name,
                    _extract_string_class_attr(node, "name"),
                    _extract_string_class_attr(node, "display_name"),
                    mod_name,
                )
            )

    def _is_component(class_name: str, visited: set[str] | None = None) -> bool:
        if class_name in _BASE_CLASS_NAMES:
            return False
        if visited is None:
            visited = set()
        if class_name in visited:
            return False
        visited.add(class_name)
        for base in bundle_bases.get(class_name, ()):
            if base == "Component" or base.endswith("Component") or base in _KNOWN_COMPONENT_BASE_NAMES:
                return True
            if base in bundle_bases and _is_component(base, visited):
                return True
        return False

    entries: dict[str, dict[str, Any]] = {}
    for class_name, name_val, display_name_val, mod_name in file_classes:
        if not _is_component(class_name):
            continue
        namespaced_id = f"ext:{bundle_name}:{class_name}@{slot}"
        if namespaced_id in entries:
            continue
        entry: dict[str, Any] = {
            "name": name_val or class_name,
            "metadata": {"module": mod_name},
        }
        if display_name_val:
            entry["display_name"] = display_name_val
        entries[namespaced_id] = entry
    return entries


def _scan_manifest_root(
    root: Path,
    *,
    slot: Literal["official", "extra"],
    claimed_bundles: set[str],
    catalog: dict[str, dict[str, Any]],
) -> None:
    try:
        source = load_manifest(root)
    except Exception:  # noqa: BLE001 - invalid manifests are skipped without aborting lookup
        return
    if str(BUNDLE_API_VERSION) not in list(source.manifest.lfx.compat):
        return
    for bundle in source.manifest.bundles:
        if bundle.name in claimed_bundles:
            continue
        bundle_root, path_error = _resolve_bundle_path(root, bundle)
        if path_error is not None or bundle_root is None:
            continue
        entries = _scan_bundle_component_entries(bundle_root, bundle.name, slot)
        if entries:
            catalog[bundle.name] = entries
            claimed_bundles.add(bundle.name)


def _resolve_inline_parent_dirs(components_path: Iterable[Path | str] | None) -> list[Path]:
    raw_entries: Iterable[Path | str]
    if components_path is None:
        env_value = os.getenv("LANGFLOW_COMPONENTS_PATH", "")
        raw_entries = [entry.strip() for entry in env_value.split(os.pathsep) if entry.strip()]
    else:
        raw_entries = components_path

    base_resolved = Path(BASE_COMPONENTS_PATH).resolve(strict=False)
    dirs: list[Path] = []
    for raw in raw_entries:
        candidate = Path(raw)
        if candidate.resolve(strict=False) == base_resolved:
            continue
        if candidate.is_dir():
            dirs.append(candidate.resolve())
    return dirs


def discover_extension_catalog_entries(
    *,
    distributions: Iterable[importlib_metadata.Distribution] | None = None,
    seed_dir_env: str | None = None,
    default_seed_dir: Path | None = DEFAULT_SEED_DIR,
    lfx_bundles_entry_points: Iterable[importlib_metadata.EntryPoint] | None = None,
    dev_state_dir: Path | None = None,
    components_path: Iterable[Path | str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Discover extension component catalog entries without importing bundle code.

    Sources run in ``_DISCOVERY_PRECEDENCE`` order so higher-precedence bundles
    claim a bundle name before lower-precedence copies are scanned.
    """
    catalog: dict[str, dict[str, Any]] = {}
    claimed_bundles: set[str] = set()

    # 1. installed (@official)
    try:
        installed_roots = _resolve_installed_manifest_roots(distributions)
        for canonical in sorted(installed_roots):
            _scan_manifest_root(
                installed_roots[canonical],
                slot=SLOT_OFFICIAL,
                claimed_bundles=claimed_bundles,
                catalog=catalog,
            )
    except Exception as exc:  # noqa: BLE001 - isolate each discovery tier
        logger.debug("Installed extension catalog discovery failed: %s", exc)

    # 2. seed (@official)
    try:
        discovered_seed, _errors = discover_seed_extensions(
            seed_dir_env=seed_dir_env,
            default=default_seed_dir,
        )
        for record in sorted(discovered_seed, key=lambda rec: str(rec.extension_root)):
            _scan_manifest_root(
                record.extension_root,
                slot=SLOT_OFFICIAL,
                claimed_bundles=claimed_bundles,
                catalog=catalog,
            )
    except Exception as exc:  # noqa: BLE001 - isolate each discovery tier
        logger.debug("Seed extension catalog discovery failed: %s", exc)

    # 3. lfx_bundles (@official)
    try:
        roots, _sentinels = _resolve_bundle_roots(lfx_bundles_entry_points)
        for root in roots:
            try:
                children = sorted(root.path.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for child in children:
                if not child.is_dir():
                    continue
                name = child.name
                if name.startswith((".", "_")) or name in SKIP_DIR_NAMES:
                    continue
                if not is_within(child, root.path):
                    continue
                if not BUNDLE_NAME_RE.match(name) or name in claimed_bundles:
                    continue
                entries = _scan_bundle_component_entries(child, name, SLOT_OFFICIAL)
                if entries:
                    catalog[name] = entries
                    claimed_bundles.add(name)
    except Exception as exc:  # noqa: BLE001 - isolate each discovery tier
        logger.debug("lfx.bundles catalog discovery failed: %s", exc)

    # 4. dev (@official)
    try:
        for entry in list_dev_extensions(state_dir=dev_state_dir):
            if entry.path.is_dir():
                _scan_manifest_root(
                    entry.path,
                    slot=SLOT_OFFICIAL,
                    claimed_bundles=claimed_bundles,
                    catalog=catalog,
                )
    except Exception as exc:  # noqa: BLE001 - isolate each discovery tier
        logger.debug("Dev extension catalog discovery failed: %s", exc)

    # 5. inline (@extra)
    try:
        for parent in _resolve_inline_parent_dirs(components_path):
            try:
                children = sorted(parent.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for child in children:
                if not child.is_dir():
                    continue
                name = child.name
                if name.startswith(".") or name in SKIP_DIR_NAMES:
                    continue
                if _is_marked_component_shim(child):
                    continue
                if not BUNDLE_NAME_RE.match(name) or name in claimed_bundles:
                    continue
                entries = _scan_bundle_component_entries(child, name, SLOT_EXTRA)
                if entries:
                    catalog[name] = entries
                    claimed_bundles.add(name)
    except Exception as exc:  # noqa: BLE001 - isolate each discovery tier
        logger.debug("Inline extension catalog discovery failed: %s", exc)

    return catalog
