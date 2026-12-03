"""Refusals the playground-artifact service can raise, each with one HTTP class."""

from __future__ import annotations

ANONYMOUS_ACTOR_MESSAGE = (
    "Anonymous public playground runs cannot create artifacts: there is no account to own them. "
    "Open the flow while signed in to keep its artifacts."
)


class PlaygroundArtifactError(Exception):
    """Base class for every artifact refusal."""


class ArtifactEmptyInputError(PlaygroundArtifactError):
    """A required field arrived blank (-> 400)."""


class ArtifactValidationError(PlaygroundArtifactError):
    """A field arrived with a value this feature cannot store (-> 422)."""


class ArtifactNotFoundError(PlaygroundArtifactError):
    """No artifact with that key belongs to this actor (-> 404)."""


class ArtifactAnonymousActorError(PlaygroundArtifactError):
    """A public/shared playground run tried to own an artifact (-> 403).

    The anonymous actor has no ``user`` row, so ``artifact.user_id`` could not point
    anywhere. Refusing loudly beats writing the artifact under someone else's account
    or dropping it silently.
    """


class ArtifactVersionConflictError(PlaygroundArtifactError):
    """Another writer claimed the version number first (-> 409)."""

    def __init__(self, message: str, *, artifact_id: object, current_version: int) -> None:
        super().__init__(message)
        self.artifact_id = artifact_id
        self.current_version = current_version
