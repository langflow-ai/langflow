"""Input rules for playground artifacts. Only ``validate_*`` functions live here."""

from __future__ import annotations

import re

from langflow.services.database.models.artifact.model import (
    ARTIFACT_CONTENT_MAX_BYTES,
    ARTIFACT_KEY_MAX_LENGTH,
    ARTIFACT_KIND_VALUES,
    ARTIFACT_LANGUAGE_MAX_LENGTH,
    ARTIFACT_SCRIPT_LIB_TOKENS,
    ARTIFACT_TITLE_MAX_LENGTH,
    ArtifactKind,
)
from langflow.services.playground_artifacts.exceptions import (
    ArtifactEmptyInputError,
    ArtifactValidationError,
)

_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_LANGUAGE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9+#._-]*$")
# Any ``src`` on a ``<script>`` tag, quoted or bare. Inline scripts carry no
# ``src`` and are allowed: they run in the same sandboxed iframe but fetch nothing.
_SCRIPT_SRC_PATTERN = re.compile(
    r"""<script\b[^>]*?\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""",
    re.IGNORECASE,
)
# Kinds rendered as a document, where a ``<script src>`` would actually load.
_SCRIPTABLE_KINDS = (ArtifactKind.HTML.value, ArtifactKind.SVG.value)
_BYTES_PER_MB = 1024 * 1024


def validate_artifact_key(key: str | None) -> str:
    """Return the slug an artifact is addressed by, lowercased."""
    candidate = (key or "").strip().lower()
    if not candidate:
        msg = "Artifact key must not be empty."
        raise ArtifactEmptyInputError(msg)
    if len(candidate) > ARTIFACT_KEY_MAX_LENGTH:
        msg = f"Artifact key must be at most {ARTIFACT_KEY_MAX_LENGTH} characters."
        raise ArtifactValidationError(msg)
    if not _KEY_PATTERN.match(candidate):
        msg = "Artifact key must be a slug: lowercase letters, digits, '.', '_' or '-', starting alphanumeric."
        raise ArtifactValidationError(msg)
    return candidate


def validate_artifact_title(title: str | None) -> str:
    candidate = (title or "").strip()
    if not candidate:
        msg = "Artifact title must not be empty."
        raise ArtifactEmptyInputError(msg)
    if len(candidate) > ARTIFACT_TITLE_MAX_LENGTH:
        msg = f"Artifact title must be at most {ARTIFACT_TITLE_MAX_LENGTH} characters."
        raise ArtifactValidationError(msg)
    return candidate


def validate_artifact_kind(kind: str | None) -> str:
    candidate = (kind or "").strip().lower()
    if not candidate:
        msg = "Artifact kind must not be empty."
        raise ArtifactEmptyInputError(msg)
    if candidate not in ARTIFACT_KIND_VALUES:
        supported = f"{', '.join(ARTIFACT_KIND_VALUES[:-1])} or {ARTIFACT_KIND_VALUES[-1]}"
        msg = f"Kind '{candidate}' isn't supported. Use {supported}."
        raise ArtifactValidationError(msg)
    return candidate


def validate_artifact_language(language: str | None, kind: str) -> str | None:
    """A language only means something for ``code``; anything else must leave it unset."""
    candidate = (language or "").strip().lower()
    if not candidate:
        return None
    if kind != ArtifactKind.CODE.value:
        msg = f"Artifact language is only allowed for kind '{ArtifactKind.CODE.value}', not '{kind}'."
        raise ArtifactValidationError(msg)
    if len(candidate) > ARTIFACT_LANGUAGE_MAX_LENGTH:
        msg = f"Artifact language must be at most {ARTIFACT_LANGUAGE_MAX_LENGTH} characters."
        raise ArtifactValidationError(msg)
    if not _LANGUAGE_PATTERN.match(candidate):
        msg = "Artifact language must be a short identifier such as 'python' or 'c++'."
        raise ArtifactValidationError(msg)
    return candidate


def validate_artifact_content(content: str | None, kind: str) -> str:
    """Check the bytes a revision wants to store, including the script policy.

    One place on purpose: every writer (the artifact tools and anything that
    reaches ``create_artifact_revision`` later) gets the same cap and the same
    script rule, stated with one number.
    """
    if not content or not content.strip():
        msg = "Artifact content is empty."
        raise ArtifactEmptyInputError(msg)
    size_bytes = len(content.encode("utf-8"))
    if size_bytes > ARTIFACT_CONTENT_MAX_BYTES:
        msg = f"Artifact is {_megabytes(size_bytes)}; the limit is {_megabytes(ARTIFACT_CONTENT_MAX_BYTES)}."
        raise ArtifactValidationError(msg)
    check_artifact_scripts(content, kind)
    return content


def check_artifact_scripts(content: str, kind: str) -> None:
    """Refuse a document artifact that loads a script from anywhere but the bundled libraries."""
    if kind not in _SCRIPTABLE_KINDS:
        return
    for match in _SCRIPT_SRC_PATTERN.finditer(content):
        src = next(group for group in match.groups() if group is not None).strip()
        if src.lower() in ARTIFACT_SCRIPT_LIB_TOKENS:
            continue
        msg = (
            f"External scripts aren't allowed. Use {ARTIFACT_SCRIPT_LIB_TOKENS[0]} or {ARTIFACT_SCRIPT_LIB_TOKENS[1]}."
        )
        raise ArtifactValidationError(msg)


def _megabytes(size_bytes: int) -> str:
    """Round bytes to one decimal of MB, dropping a trailing ``.0``."""
    value = round(size_bytes / _BYTES_PER_MB, 1)
    return f"{value:g} MB"
