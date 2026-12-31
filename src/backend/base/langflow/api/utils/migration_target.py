"""What the last two steps of a migration need: checking the copy, and starting the new instance.

The check of the copy runs Langflow's own integrity check against what the copies wrote,
before any new instance has started on it, and reads each of its results beside what the
check of this instance said of the same thing. "Start the new instance" hands the admin
the settings a Langflow server has to start with so that it runs on that same place.
What is here holds no state.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lfx.base.knowledge_bases.backends.mongodb import DEFAULT_URI_VARIABLE as _MONGODB_URI_VARIABLE
from lfx.utils.env_var_security import is_protected_env_var

from langflow.api.utils.migration_copies import DIAL_SETTINGS as _DIAL_SETTINGS
from langflow.api.utils.migration_copies import bucket_environment, foreign_environment
from langflow.services.database.sqlite_to_postgres import _sync_postgres_url

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

# The step that checks what the copies wrote. Its command is a run, like a copy.
CHECK_STEP = "check_target"
# What migration-preflight calls a check that check-integrity runs, when it runs it against this instance.
_HERE = "source: "
# One entry of a setting that says which stores this server may dial: a switch, a host, an address, or a range
# with its width or its mask.
_HOST = re.compile(r"[\w.*:\[\]-]+(/[\d.]{1,15})?")
# What stands in for a value that is not printed.
_SAME = "<same value as this instance>"


def start_settings(
    *,
    database: str | None,
    files: dict[str, Any] | None,
    vectors: str | None,
    auto_login: bool,
    superuser: str,
    source_env: dict[str, str] | None = None,
    opensearch_variables: Iterable[str] = (),
    token_signing_key: bool = False,
    legacy_mode: bool = False,
) -> list[dict[str, Any]]:
    """The settings a new instance starts with, in the order a page prints them.

    database and vectors say where each is ("db.internal:5432/langflow"), with no user and no
    password, and files names the bucket, the prefix and the endpoint. Nothing here is a
    secret. Where the admin has to put something in, the value says what in angle brackets
    and fill is true. token_signing_key says this instance has one, and legacy_mode that it
    writes the legacy formats.
    """
    settings: list[dict[str, Any]] = []

    def add(name: str, value: str, *, fill: bool = False) -> None:
        settings.append({"name": name, "value": value, "fill": fill})

    if database:
        add("LANGFLOW_DATABASE_URL", f"postgresql://<user>:<password>@{database}", fill=True)
    # The new instance opens what this one encrypted, so it has to hold the same key.
    add("LANGFLOW_SECRET_KEY", "<secret key>", fill=True)
    # Sessions signed with a separate key stay valid only if the new instance holds that key too. Only a
    # placeholder is printed, and the mode is kept so that the new instance writes what this one does.
    if token_signing_key:
        add("LANGFLOW_TOKEN_SIGNING_KEY", "<token-signing key>", fill=True)
    if legacy_mode:
        add("LANGFLOW_SECRET_KEY_MODE", "legacy")  # pragma: allowlist secret
    if files:
        add("LANGFLOW_STORAGE_TYPE", "s3")
        add("LANGFLOW_OBJECT_STORAGE_BUCKET_NAME", files["bucket"])
        add("LANGFLOW_OBJECT_STORAGE_PREFIX", files["prefix"])
        add("AWS_ACCESS_KEY_ID", "<access key id>", fill=True)
        add("AWS_SECRET_ACCESS_KEY", "<secret access key>", fill=True)
        if files.get("endpoint_url"):
            add("AWS_ENDPOINT_URL", files["endpoint_url"])
    if vectors:
        add("PGVECTOR_CONNECTION_STRING", f"postgresql+psycopg://<user>:<password>@{vectors}", fill=True)
    # What a first boot does with the default superuser depends on these, so the new instance is given
    # what this one runs with. The check of the default superuser says more.
    add("LANGFLOW_AUTO_LOGIN", "true" if auto_login else "false")
    if not auto_login:
        add("LANGFLOW_SUPERUSER", superuser)
        add("LANGFLOW_SUPERUSER_PASSWORD", "<password>", fill=True)
    environment = source_env or {}
    # The integrity check keeps these policies. Without them, an existing remote knowledge base can
    # pass the check here and be refused by the new instance, even when its URL is a copied variable.
    for name in _DIAL_SETTINGS:
        # As the policies read a list: what stands between the commas, with the space around it dropped.
        # No space is put back, so that a shell takes the line as one value.
        entries = [entry.strip() for entry in environment.get(name, "").split(",") if entry.strip()]
        if not entries:
            continue
        # A switch, or a list of hosts and ranges, is printed. Any other shape, a URL above all, can hold
        # a user, a password or a token, so only its name is.
        if all(_HOST.fullmatch(entry) for entry in entries):
            add(name, ",".join(entries))
        else:
            add(name, _SAME, fill=True)
    named = {setting["name"] for setting in settings}
    # Despite its name, opensearch_variables holds every remote knowledge base's variable names
    # (OpenSearch and MongoDB Atlas); the parameter keeps its name for existing callers.
    for name in sorted(set(opensearch_variables) - named):
        # A knowledge base never reads a protected name from the environment, so the new instance has
        # no use for it there. MONGODB_ATLAS_URI is the exception: it is reserved so flows can't read
        # it, while the MongoDB backend reads it directly as the operator's setting.
        if environment.get(name) and (name == _MONGODB_URI_VARIABLE or not is_protected_env_var(name)):
            # Even a URL can contain credentials. Keep only its variable name, never its value.
            add(name, _SAME, fill=True)
    return settings


def opensearch_variables(knowledge_bases: Iterable[tuple[str, Mapping[str, Any] | None]]) -> list[str]:
    """The environment variable names an existing OpenSearch knowledge base may still need."""
    fields = (
        ("url_variable", "OPENSEARCH_URL"),
        ("username_variable", "OPENSEARCH_USERNAME"),
        ("password_variable", "OPENSEARCH_PASSWORD"),
    )
    return _variable_names(knowledge_bases, "opensearch", fields)


def mongodb_variables(knowledge_bases: Iterable[tuple[str, Mapping[str, Any] | None]]) -> list[str]:
    """The environment variable names an existing MongoDB Atlas knowledge base may still need.

    Only the two default names: the backend reads no other name from the environment (a custom
    name must be a Langflow variable, which moves with the database). The database name is not a
    secret, but the new instance still needs it to find the same chunks.
    """
    if not any(backend == "mongodb" for backend, _config in knowledge_bases):
        return []
    return ["MONGODB_ATLAS_DB_NAME", _MONGODB_URI_VARIABLE]


def _variable_names(
    knowledge_bases: Iterable[tuple[str, Mapping[str, Any] | None]],
    backend_type: str,
    fields: tuple[tuple[str, str], ...],
) -> list[str]:
    """Each ``(field, default)`` variable name the knowledge bases on ``backend_type`` read.

    Only names: never a value. A name that isn't a valid environment variable name is skipped.
    """
    names = set()
    for backend, config in knowledge_bases:
        if backend != backend_type:
            continue
        for field, default in fields:
            name = (config or {}).get(field) or default
            if isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                names.add(name)
    return sorted(names)


def check_command() -> list[str]:
    """The command that checks an instance against itself. It reads, and writes nothing."""
    return [sys.executable, "-m", "langflow", "check-integrity", "--json"]


def check_environment(
    source_env: dict[str, str],
    secrets: dict[str, Any],
    destinations: dict[str, Any],
    own_bucket: dict[str, Any] | None,
    empty_folder: str,
) -> dict[str, str]:
    """The environment that points the integrity check at what the new instance will run on.

    source_env is the server's environment with what points a command at this instance,
    secrets what this worker was given of the destination, and destinations what the record
    says of it. own_bucket is where this instance already keeps its files, when that is a
    bucket: the new instance reads them there too. empty_folder stands for the new instance's
    own folders, which hold nothing of this one. Raises KeyError when a secret the check needs
    is not there, because the next place to read would be this instance.
    """
    # The key is the same on both sides: the new instance opens what this one encrypted.
    env = foreign_environment(source_env, keep=("LANGFLOW_SECRET_KEY", "LANGFLOW_SECRET_KEY_MODE", *_DIAL_SETTINGS))
    env["LANGFLOW_CONFIG_DIR"] = empty_folder
    env["LANGFLOW_KNOWLEDGE_BASES_DIR"] = str(Path(empty_folder) / "knowledge_bases")
    own_database = source_env["LANGFLOW_DATABASE_URL"]
    # An instance already on PostgreSQL keeps its database, and the new instance runs on it.
    on_postgresql = own_database.startswith("postgres")
    env["LANGFLOW_DATABASE_URL"] = own_database if on_postgresql else _sync_postgres_url(secrets["database_url"])
    if "vectors" in destinations and not on_postgresql:
        # The knowledge bases went into the destination database, as pgvector tables.
        env["PGVECTOR_CONNECTION_STRING"] = env["LANGFLOW_DATABASE_URL"]
    elif "PGVECTOR_CONNECTION_STRING" in source_env:
        # The store this server reads knowledge bases in pgvector from, and the new instance after it.
        env["PGVECTOR_CONNECTION_STRING"] = source_env["PGVECTOR_CONNECTION_STRING"]
    bucket = destinations.get("files") or own_bucket
    if bucket:
        env["LANGFLOW_STORAGE_TYPE"] = "s3"
        env["LANGFLOW_OBJECT_STORAGE_BUCKET_NAME"] = bucket["bucket"]
        env["LANGFLOW_OBJECT_STORAGE_PREFIX"] = bucket["prefix"]
    if "files" in destinations:
        env.update(bucket_environment(secrets["files"]))
    elif own_bucket:
        # This instance's own bucket, reached the way this server reaches it.
        env.update({name: value for name, value in source_env.items() if name.startswith("AWS_")})
    return env


def compare(there: list[dict[str, Any]], here: list[dict[str, Any]], accepted: set[str]) -> dict[str, Any]:
    """The destination's checks, each beside what the check of this instance said of the same thing.

    there is what check-integrity printed for the destination. here is the report of the
    check this instance passed, where migration-preflight names each of those checks
    "source: <name>", and accepted the names of the ones that failed there and that the
    admin accepted. Two results are the same when their status and their summary are: a
    summary counts what the check read and names no place. The examples under a failure are
    a sample of at most five, in no fixed order, so they are shown and not compared. An
    accepted failure that reads the same on the destination is the same. One that reads
    otherwise there is a difference.
    """
    mine = {check["name"].removeprefix(_HERE): check for check in here if check["name"].startswith(_HERE)}
    checks = []
    for check in there:
        twin = mine.get(check["name"])
        checks.append(
            {
                "name": check["name"],
                "there": {
                    "status": check["status"],
                    "summary": check["summary"],
                    "problems": check.get("problems", []),
                },
                "here": {"status": twin["status"], "summary": twin["summary"]} if twin else None,
                "same": bool(twin) and (twin["status"], twin["summary"]) == (check["status"], check["summary"]),
                "accepted": f"{_HERE}{check['name']}" in accepted,
            }
        )
    # A report with no check in it says nothing, so it is not one that passed.
    return {"ok": bool(checks) and all(check["same"] for check in checks), "checks": checks}


def check_outcome(
    run: dict[str, Any], events: dict[str, dict[str, Any]], here: list[dict[str, Any]], accepted: set[str]
) -> dict[str, Any]:
    """What the record keeps of a check of the copy that has ended.

    run is its status from migration_runs, and events the last one of each kind it printed.
    check-integrity exits with an error when a check fails. That is a result and no crash,
    so a run that printed its report ended done, whatever its exit code. A run with no
    report is kept with the code that explains it: crashed, cancelled or interrupted.
    """
    report = events.get("report")
    if report and run["status"] in {"done", "failed"}:
        outcome = {"status": "done", "error": None, "report": compare(report["checks"], here, accepted)}
    elif run["status"] in {"done", "failed"}:
        # A command that died without a word leaves only its last lines on stderr.
        outcome = {"status": "failed", "error": {"code": "crashed", "message": run["stderr"]}, "report": None}
    else:
        outcome = {"status": run["status"], "error": {"code": run["status"]}, "report": None}
    return {**outcome, "finished_at": run["finished_at"]}
