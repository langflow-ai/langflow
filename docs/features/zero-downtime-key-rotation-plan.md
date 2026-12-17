# Zero-Downtime Key Rotation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let operators rotate `LANGFLOW_SECRET_KEY` and the RS256/RS512 private key with rolling restarts only, and end every session at once after a leak.

**Architecture:** A new `keyring` module owns every use of the secret key and RSA keys: the active key encrypts and signs, and fallback keys from two new settings decrypt and verify. Three new `langflow secrets` commands (`key-id`, `reencrypt`, `sign-out-all`) and an extended `audit` let an operator move stored values to the active key while Langflow serves, and prove nothing still depends on the old key.

**Tech Stack:** Python 3.11–3.14, `cryptography` (Fernet, MultiFernet, AES-GCM, HKDF), PyJWT, SQLAlchemy Core, pydantic-settings, Typer, pytest.

**Spec:** `docs/features/zero-downtime-key-rotation.md` (read it first; this plan argues from it).

## Global Constraints

- Setting names: `LANGFLOW_SECRET_KEY_FALLBACKS` (field `SECRET_KEY_FALLBACKS: SecretStr`, default empty) and `LANGFLOW_PUBLIC_KEY_FALLBACKS` (field `PUBLIC_KEY_FALLBACKS: str`, default empty), both in `AuthSettings`. Not `list[str]`.
- Fallback list parsing: split `SECRET_KEY_FALLBACKS` on `,`; drop entries that are empty or whitespace-only; keep every other entry verbatim (no stripping), so a key behaves identically whether active or fallback.
- Secret key ID: `hmac.new(b"langflow/keyring/key-id/v1", key.encode(), hashlib.sha256).hexdigest()[:16]`.
- RSA key ID: RFC 7638 JWK thumbprint (SHA-256, base64url without padding) of the public key.
- A fallback key never encrypts or signs.
- `verify_jwt` raises only PyJWT exceptions: `InvalidSignatureError` for an unknown `kid` or when no key verifies, `DecodeError` for a non-string `kid`, other PyJWT errors unchanged. Always `algorithms=[settings.auth_settings.ALGORITHM]`.
- Stored ciphertext format, the offline `langflow secrets rotate`, the `secret_rotation` table, and `scripts/migrate_secret_key.py` do not change.
- Secrets commands read key material only from named environment variables, print JSON, never print keys or values, and sanitize driver and plugin errors as `cli/secrets.py` does today.
- Run Python through `uv run`. `make lint` must pass with no new `ty-baseline.json` entries. Commit with `uv run git commit` and Conventional Commit messages. No AI attribution or co-author trailers.
- Backend tests: `uv run pytest <path> -v`. lfx tests: `cd src/lfx && uv sync --dev && uv run pytest <path> -v`.
- PostgreSQL tests use `@pytest.mark.real_services` and skip unless `LANGFLOW_TEST_DATABASE_URI` is set; build the sync URL as `src/backend/tests/unit/background_execution/conftest.py` does.

## Review Focus

1. **A key with surrounding whitespace or a trailing newline** (common when a Kubernetes secret is made from a file): the same string must give the same Fernet key, key ID, and HMAC whether active or fallback, and startup warns without printing it. Test in Task 1.
2. **A short (< 32 character) fallback key holding values written before 1.10.1**: those values must still open. Test in Task 1.
3. **An installation missing some inventory tables** (no enterprise tables, or an older schema): `reencrypt` and `audit` skip absent tables. Test in Task 5.
4. **Non-ASCII text inside JSON columns** (an MCP header such as `héllo`) on SQLite and on PostgreSQL `JSON` and `JSONB`: the compare-and-swap must still match. Test in Task 5.
5. **RS512 instead of RS256**: same key IDs, verification with `algorithms=["RS512"]`. Test in Task 3.

---

### Task 1: Fallback settings and the keyring for encryption

**Files:**
- Modify: `src/lfx/src/lfx/services/settings/auth.py` (add two fields after `PUBLIC_KEY`)
- Create: `src/backend/base/langflow/services/auth/keyring.py`
- Modify: `src/backend/base/langflow/services/auth/utils.py:498-521` (`get_fernet`, `get_fernet_for_decryption` delegate)
- Modify: `src/backend/base/langflow/services/auth/service.py` (`decrypt_api_key` failure log)
- Modify: `src/backend/base/langflow/services/utils.py:852` (`initialize_services` calls `keyring.check_and_log` right after `register_all_service_factories()`)
- Modify: `src/backend/base/langflow/cli/preflight.py:268` (`probe_secret_key` also fails on invalid fallbacks)
- Test: `src/lfx/tests/unit/services/settings/test_key_fallback_settings.py` (new)
- Test: `src/backend/tests/unit/services/auth/test_keyring.py` (new)
- Test: `src/backend/tests/unit/services/auth/test_decrypt_api_key.py`, `src/backend/tests/unit/test_cli_preflight.py`

**Interfaces:**
- Produces, in `langflow.services.auth.keyring`:
  - `class KeyringError(ValueError)`. Messages name a fallback by its 1-based position, never its value.
  - `parse_secret_fallbacks(raw: str) -> tuple[str, ...]`
  - `secret_key_id(key: str) -> str`
  - `secret_keys(settings_service) -> tuple[str, ...]`: active first, then parsed fallbacks.
  - `encryptor(settings_service) -> Fernet`
  - `decryptor(settings_service) -> MultiFernet`
  - `validate(settings_service) -> None`: raises `KeyringError`. Task 3 extends it for public keys.
  - `check_and_log(settings_service) -> None`: `validate`, then one INFO line with the active key ID and fallback key IDs, plus a WARNING per key (active or fallback) with leading or trailing whitespace, naming only its key ID.

- [ ] **Step 1: Write the failing lfx settings tests**

`test_fallbacks_default_empty` (both fields empty), `test_secret_fallbacks_read_from_env_verbatim` (env `"a,b"` gives `"a,b"`, no JSON parse error), `test_fallbacks_never_written_to_config_dir` (with both env vars set, no file under `CONFIG_DIR` contains either value).

- [ ] **Step 2: Run them and see them fail** (`cd src/lfx && uv run pytest tests/unit/services/settings/test_key_fallback_settings.py -v`; expect attribute errors).

- [ ] **Step 3: Add the two fields** with descriptions taken from the spec's settings table.

- [ ] **Step 4: Run the lfx tests and see them pass.**

- [ ] **Step 5: Write the failing keyring tests** in `test_keyring.py`, using a `SimpleNamespace(auth_settings=AuthSettings(CONFIG_DIR=...))` settings stand-in as `test_decrypt_api_key.py` does:

```python
def test_parse_keeps_entries_verbatim_and_drops_blank_ones():
    assert parse_secret_fallbacks("a,b, c,,\n") == ("a", "b", " c")

def test_secret_key_id_is_hmac_prefix():
    expected = hmac.new(b"langflow/keyring/key-id/v1", b"k" * 40, hashlib.sha256).hexdigest()[:16]
    assert secret_key_id("k" * 40) == expected
```

Also: `test_encryptor_uses_active_key_only` (the fallback's own Fernet raises `InvalidToken` on the result), `test_decryptor_opens_values_under_each_fallback`, `test_decryptor_opens_pre_1_10_1_value_under_short_fallback` (encrypt with `Fernet(_ensure_legacy_fernet_key("short-old"))`), `test_decryptor_rejects_unknown_key`, `test_validate_rejects_fallback_equal_to_active`, `test_validate_rejects_unusable_fallback` (`"x" * 40`; message contains `"fallback 1"` and not the value), `test_same_key_with_newline_matches_as_active_and_fallback` (a value encrypted while `"K\n"` was active opens when `"K\n"` is the last fallback, and both report one key ID), `test_check_and_log_names_key_ids_only` (log has both IDs and no key material; a whitespace key logs a warning).

- [ ] **Step 6: Run them and see them fail** (`uv run pytest src/backend/tests/unit/services/auth/test_keyring.py -v`; import error).

- [ ] **Step 7: Implement `keyring.py`** with the interfaces above. `decryptor` orders keys active first, then fallbacks, with each short key followed by its legacy key (reuse `ensure_fernet_key` and `_ensure_legacy_fernet_key` from `auth/utils.py`). Make `get_fernet` return `encryptor(...)` and `get_fernet_for_decryption` return `decryptor(...)`.

- [ ] **Step 8: Run the keyring tests and see them pass.**

- [ ] **Step 9: Write the failing wiring tests.** In `test_decrypt_api_key.py`: `test_wrong_key_log_names_tried_key_ids` (with one fallback configured, the failure log contains both key IDs and neither key). In `test_cli_preflight.py`: `test_probe_secret_key_fails_on_unusable_fallback`.

- [ ] **Step 10: Implement the wiring.** Change the `decrypt_api_key` failure log, call `keyring.validate` in `probe_secret_key`, and call `keyring.check_and_log` in `initialize_services`.

- [ ] **Step 11: Run all three test files and see them pass.**

- [ ] **Step 12: Commit** with message `feat(auth): add fallback secret keys for decryption`.

---

### Task 2: SSO secret and maintenance signatures accept fallback keys

**Files:**
- Modify: `src/backend/base/langflow/services/database/models/auth/sso_secret.py:62-81,130-160`
- Modify: `src/backend/base/langflow/services/task/maintenance.py:16-43`
- Test: `src/backend/tests/unit/test_sso_secrets.py`, `src/backend/tests/unit/test_maintenance_signature.py` (new)

**Interfaces:**
- Consumes: `keyring.secret_keys`.
- Produces: `sso_secret._derive_key_from(secret: str) -> bytes` (the existing HKDF, taking a key instead of settings).

- [ ] **Step 1: Write the failing tests.** `test_sso_secret_under_fallback_decrypts`, `test_sso_secret_encrypts_with_active_key` (a settings object with only the old key can't decrypt the result), `test_sso_secret_unknown_key_raises_sso_secret_error`, `test_maintenance_signature_from_fallback_key_verifies` (sign with settings whose active key is old; verify with settings whose active key is new and fallback is old; `verified_task_caller` returns the caller UUID), `test_maintenance_signature_from_unknown_key_rejected`.

- [ ] **Step 2: Run them and see them fail.**

- [ ] **Step 3: Implement.** `encrypt_sso_client_secret` uses `_derive_key_from(secret_keys(s)[0])`. `decrypt_sso_client_secret` tries each key in `secret_keys(s)` and raises `SSOSecretError` only when all fail. `_signature` gains a `secret: str` parameter; signing passes the active key, and `verified_task_caller` accepts a match against any key in `secret_keys(s)`, each compared with `hmac.compare_digest`.

- [ ] **Step 4: Run the tests and see them pass**, plus the existing `test_sso_secrets.py` and maintenance tests.

- [ ] **Step 5: Commit** with message `feat(auth): accept fallback keys for SSO secrets and maintenance signatures`.

---

### Task 3: Token signing and verification through the keyring

**Files:**
- Modify: `src/backend/base/langflow/services/auth/keyring.py`
- Modify: `src/backend/base/langflow/services/auth/service.py:532-545` (`_authenticate_with_token`), `:1524-1540` (`create_token`), `:1708-1725` (`create_refresh_token`)
- Modify: `src/backend/base/langflow/services/auth/refresh_tokens.py:91-105` (`revoke_refresh_token`)
- Modify: `src/backend/base/langflow/services/auth/utils.py:134-167` (docstrings on `get_jwt_verification_key` and `get_jwt_signing_key` only)
- Test: `src/backend/tests/unit/services/auth/test_keyring_jwt.py` (new), `src/backend/tests/unit/services/auth/test_auth_service.py`, `src/backend/tests/unit/services/auth/test_external_auth.py`

**Interfaces:**
- Consumes: `keyring.secret_keys`, `keyring.secret_key_id`, `keyring.validate`.
- Produces, in `langflow.services.auth.keyring`:
  - `public_key_fallbacks(settings_service) -> tuple[str, ...]`: each PEM block in `PUBLIC_KEY_FALLBACKS`.
  - `rsa_key_id(public_key_pem: str) -> str`
  - `sign_jwt(settings_service, payload: dict) -> str`
  - `verify_jwt(settings_service, token: str, **decode_options) -> dict`: implements the six steps in the spec's "Token verification" section.

- [ ] **Step 1: Write the failing unit tests** in `test_keyring_jwt.py`:
  - `test_sign_sets_kid_to_active_key_id`, parametrized: HS256 gives `secret_key_id(SECRET_KEY)`, and RS256 gives `rsa_key_id(PUBLIC_KEY)`
  - `test_verify_accepts_fallback_signed_token_with_kid`
  - `test_verify_accepts_fallback_signed_token_without_kid` (sign with `jwt.encode` and no headers)
  - `test_verify_unknown_kid_raises_invalid_signature`
  - `test_verify_non_string_kid_raises_decode_error` (`headers={"kid": 7}`)
  - `test_expired_fallback_token_raises_expired_signature`
  - `test_verify_with_rsa_public_key_fallback`, parametrized over `RS256` and `RS512`
  - `test_rsa_key_id_matches_rfc7638_example`: build the public key from the `n` and `e` in RFC 7638 section 3.1 and assert `"NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs"`
  - `test_validate_rejects_bad_or_duplicate_public_key_fallback`
  - `test_hs256_ignores_public_key_fallbacks_with_warning`

- [ ] **Step 2: Run them and see them fail.**

- [ ] **Step 3: Implement** `public_key_fallbacks`, `rsa_key_id` (build the JWK with `jwt.algorithms.RSAAlgorithm.to_jwk(key, as_dict=True)`, then hash the compact JSON of `e`, `kty`, `n` in that order), `sign_jwt`, `verify_jwt`, and the public-key rules in `validate`.

- [ ] **Step 4: Run the unit tests and see them pass.**

- [ ] **Step 5: Write the failing wiring tests:**
  - `test_access_token_signed_by_fallback_authenticates` in `test_auth_service.py`: make a token under settings whose active key is old, then authenticate under settings with active new and fallback old.
  - `test_refresh_of_fallback_token_returns_active_kid` in `test_auth_service.py`.
  - `test_revoke_refresh_token_signed_by_fallback` in `test_auth_service.py`.
  - `test_external_token_with_foreign_kid_falls_through_to_external_auth` in `test_external_auth.py`.

- [ ] **Step 6: Replace the four `jwt.encode`/`jwt.decode` calls** with `sign_jwt` and `verify_jwt`, passing each caller's existing decode options. Leave callers' exception handling unchanged. Add the spec's docstring note to `get_jwt_*_key`.

- [ ] **Step 7: Run the wiring tests and the whole `src/backend/tests/unit/services/auth/` directory, and see them pass.**

- [ ] **Step 8: Commit** with message `feat(auth): sign tokens with key IDs and verify against fallback keys`.

---

### Task 4: Audit by key and `secrets key-id`

**Files:**
- Modify: `src/backend/base/langflow/services/secrets/crypto.py`
- Modify: `src/backend/base/langflow/services/secrets/rotation.py` (`AuditReport`, `_scan`, `audit`)
- Modify: `src/backend/base/langflow/cli/secrets.py` (`audit_command`, new `key_id_command`)
- Test: `src/backend/tests/unit/services/secrets/test_rotation.py`, `src/backend/tests/unit/cli/test_secrets_cli.py` (new)

**Interfaces:**
- Consumes: `keyring.secret_key_id`, `keyring.parse_secret_fallbacks`.
- Produces:
  - `crypto.decrypt_with_keys(encrypted: str, keys: Sequence[str]) -> tuple[str, int]`, raising `InvalidToken` when no key opens it.
  - `crypto.decrypt_sso_secret_with_keys(envelope: str, keys: Sequence[str]) -> tuple[str, int]`, raising `InvalidTag` or `ValueError`.
  - `AuditReport` gains `active_key_id: str | None = None`, `by_key: dict[str, int]` (default empty), and `under_fallback: int = 0`.
  - `audit(conn, key, *, fallbacks: Sequence[str] = (), participants=()) -> AuditReport`.
  - `_scan(conn, keys: Sequence[str], locations, *, new_key=None)`: decrypts with `keys` and counts by key. The offline `rotate`/`rewrap` pass `(old_key,)` and `(new_key,)` and behave as before.
  - CLI: `langflow secrets audit [--fallback-keys-env NAME] [--require-active --expect-active-key-id ID]`, and `langflow secrets key-id --key-env NAME`, which prints `{"key_id": "<id>"}`.

- [ ] **Step 1: Write the failing tests.**
  - In `test_rotation.py`: `test_audit_counts_values_by_key`. Seed under old, then re-encrypt one variable under new. `audit(conn, new, fallbacks=(old,))` gives `active_key_id == secret_key_id(new)`, `by_key[secret_key_id(new)] == 1`, `by_key[secret_key_id(old)] == report.encrypted - 1`, and `under_fallback == report.encrypted - 1`.
  - Also in `test_rotation.py`: `test_audit_without_fallbacks_keeps_previous_counts`. The existing rotate tests must pass unmodified.
  - In `test_secrets_cli.py` (Typer `CliRunner`, SQLite file database): `test_require_active_exits_1_while_values_under_fallback`, `test_require_active_exits_1_with_only_unreadable_values`, `test_require_active_refuses_mismatched_key_id`, `test_require_active_requires_expected_key_id`, `test_plain_audit_still_exits_1_on_unreadable`, `test_key_id_prints_keyring_id`.

- [ ] **Step 2: Run them and see them fail.**

- [ ] **Step 3: Implement** the crypto helpers, the `_scan` and `audit` changes, and both commands.

- [ ] **Step 4: Run `src/backend/tests/unit/services/secrets/`, `test_secrets_cli.py`, and `src/backend/tests/integration/cli/test_secrets_rotation.py`, and see them pass.**

- [ ] **Step 5: Commit** with message `feat(secrets): report stored values by key and add secrets key-id`.

---

### Task 5: `langflow secrets reencrypt`

**Files:**
- Create: `src/backend/base/langflow/services/secrets/online.py`
- Modify: `src/backend/base/langflow/services/secrets/rotation.py` (protocol docstring: optional `supports_online_reencrypt: bool`)
- Modify: `src/backend/base/langflow/cli/secrets.py` (new `reencrypt_command`)
- Create: `src/backend/tests/unit/services/secrets/conftest.py` (move the seeded SQLite database from `test_rotation.py` into a `seeded_engine(tmp_path, key)` factory used by both files)
- Test: `src/backend/tests/unit/services/secrets/test_online_reencrypt.py` (new), `src/backend/tests/unit/cli/test_secrets_cli.py`

**Interfaces:**
- Consumes: `rotation.LOCATIONS`, `rotation._locations`, `rotation._paths`, `rotation._get`, `rotation._set`, `rotation.audit` (with `fallbacks`), `crypto.decrypt_with_keys`, `crypto.decrypt_sso_secret_with_keys`, `crypto.encrypt_with_key`, `crypto.encrypt_sso_secret_with_key`.
- Produces:
  - `@dataclass ReencryptReport: passes: int; reencrypted: int; misses: int; audit: AuditReport`
  - `reencrypt(*, engine: Engine, active_key: str, fallback_keys: Sequence[str], participants: Iterable[RotationParticipant] = (), batch_size: int = 200, max_passes: int = 3) -> ReencryptReport`, raising `RotationError` when a participant lacks `supports_online_reencrypt` or on a sanitized failure.
  - `_run_pass(...)`: one full pass over all locations. A private seam that tests may wrap.
  - CLI: `langflow secrets reencrypt --expect-active-key-id ID [--key-env] [--fallback-keys-env] [--database-url-env] [--batch-size]`. It prints `{"reencrypt": asdict(report)}` and exits 0 only when every value opens with the active key and the format check passes.

Algorithm per location: page by primary key (`WHERE pk > :last ORDER BY pk LIMIT :batch_size`, plus the `Credential` filter for `variable`), reading `pk` and `CAST(column AS TEXT)` outside any write transaction. Decide each row's replacement in Python. Then write the batch in one short transaction, each row as `UPDATE ... WHERE pk = :id AND CAST(column AS TEXT) = :as_read`; zero rows matched counts as a miss. Bind the parsed value for columns whose reflected type is `sqlalchemy.types.JSON`, and `json.dumps(value)` for text columns. Skip tables absent from the database.

- [ ] **Step 1: Move the seeded database fixture** into `conftest.py`, and confirm `test_rotation.py` still passes.

- [ ] **Step 2: Write the failing tests:**
  - `test_reencrypt_moves_every_fallback_value_to_active_key`: afterward, `audit(conn, new)` has no failures and the same `encrypted` count as before.
  - `test_reencrypt_twice_changes_nothing`: the second `reencrypted == 0`.
  - `test_reencrypt_reports_and_keeps_unreadable_values`: a value under a third key is in `audit.failures` and unchanged.
  - `test_reencrypt_miss_does_not_overwrite_concurrent_write`: wrap `online.encrypt_with_key` so its first call writes that row under the active key through a separate `engine.begin()`. Expect `misses >= 1`, and the row holds the concurrent value.
  - `test_reencrypt_fixes_stale_write_back_on_next_pass`: wrap `_run_pass` to write an old-key value back after pass 1. Expect `audit.under_fallback == 0` and `passes >= 2`.
  - `test_reencrypt_refuses_participant_without_online_support`: the database is unchanged.
  - `test_reencrypt_skips_missing_tables`: no `sso_config` table.
  - `test_reencrypt_non_ascii_json_values_sqlite`: an MCP header value `"héllo"`.
  - `test_reencrypt_postgres_json_and_jsonb_columns`: marked `real_services`; real `JSON` `mcp_server.config` and `JSONB` `job.job_metadata` holding non-ASCII values.
  - In `test_secrets_cli.py`: `test_reencrypt_refuses_mismatched_key_id` (database unchanged) and `test_reencrypt_exit_codes`.

- [ ] **Step 3: Run them and see them fail.**

- [ ] **Step 4: Implement `online.py` and the command.**

- [ ] **Step 5: Run the secrets tests and the CLI tests, and see them pass.** With `LANGFLOW_TEST_DATABASE_URI` set, also run `-m real_services` on the new file.

- [ ] **Step 6: Commit** with message `feat(secrets): re-encrypt fallback-key values while Langflow serves`.

---

### Task 6: `langflow secrets sign-out-all`

**Files:**
- Create: `src/backend/base/langflow/services/secrets/sessions.py`
- Modify: `src/backend/base/langflow/cli/secrets.py` (new `sign_out_all_command`)
- Test: `src/backend/tests/unit/services/secrets/test_sign_out_all.py` (new)

**Interfaces:**
- Produces: `sign_out_all(engine: Engine) -> int`. It sets every `user.session_version` to its own `secrets.token_urlsafe(32)` in one transaction, and returns the number of users. CLI: `langflow secrets sign-out-all [--database-url-env NAME]` prints `{"users_signed_out": n}`.

- [ ] **Step 1: Write the failing tests:**
  - `test_sign_out_all_sets_distinct_session_versions` (minimal `user` table).
  - `test_existing_token_rejected_after_sign_out_all`: with the `client` and `logged_in_headers` fixtures, run `sign_out_all(create_engine(os.environ["LANGFLOW_DATABASE_URL"]))`. The `client` fixture sets that variable to a `sqlite:///` file URL. Expect `GET /api/v1/users/whoami` to return 401.
  - `test_token_forged_without_session_version_rejected_after_sign_out_all`.
  - `test_api_key_still_works_after_sign_out_all` (`created_api_key` fixture).

- [ ] **Step 2: Run them and see them fail.**

- [ ] **Step 3: Implement `sign_out_all` and the command.**

- [ ] **Step 4: Run the tests and see them pass.**

- [ ] **Step 5: Commit** with message `feat(secrets): add sign-out-all for leak response`.

---

### Task 7: Integrity check and instance migration

**Files:**
- Modify: `src/backend/base/langflow/cli/integrity.py:193-235` (`check_credentials`, new `count_values_under_fallback`)
- Modify: `src/backend/base/langflow/cli/migration_preflight.py:436-445` (`_settings_with_key`)
- Modify: `src/backend/base/langflow/api/v1/migration.py:722` (`start_copy`)
- Test: `src/backend/tests/unit/cli/test_integrity.py`, `src/backend/tests/unit/cli/test_migration_preflight.py`, `src/backend/tests/unit/api/v1/test_migration_copy_runs.py`

**Interfaces:**
- Consumes: `keyring.decryptor`, `keyring.secret_keys`, `sso_secret` decryption from Task 2.
- Produces: `count_values_under_fallback(session: AsyncSession, settings_service=None) -> int`.

- [ ] **Step 1: Write the failing tests:**
  - `test_check_credentials_counts_fallback_values_as_readable` (the detail reports how many).
  - `test_count_values_under_fallback`.
  - `test_target_key_check_ignores_current_fallbacks`: with a value under a fallback, the target-key check fails.
  - `test_copy_database_refused_while_values_under_fallback`: 409 with `{"code": "values_under_fallback_key"}`.
  - `test_copy_database_allowed_with_fallbacks_configured_but_unused`.

- [ ] **Step 2: Run them and see them fail.**

- [ ] **Step 3: Implement.** `_settings_with_key` also sets `SECRET_KEY_FALLBACKS=SecretStr("")`. `start_copy` checks only for `step_id == "copy_database"`.

- [ ] **Step 4: Run the tests and see them pass.**

- [ ] **Step 5: Commit** with message `fix(migration): account for fallback keys in integrity and migration checks`.

---

### Task 8: Rolling-rotation test

**Files:**
- Test: `src/backend/tests/unit/services/secrets/test_rolling_rotation.py` (new)
- Modify: `docs/features/zero-downtime-key-rotation.md` (status line only)

**Interfaces:**
- Consumes: `keyring.encryptor`, `keyring.decryptor`, `keyring.sign_jwt`, `keyring.verify_jwt`, `online.reencrypt`, `rotation.audit`.

- [ ] **Step 1: Write the test.** Build settings stand-ins for C0 (active old), C1 (active old, fallback new), C2 (active new, fallback old), and C3 (active new). For each neighboring pair (C0, C1) and (C1, C2), a value either encrypts opens under both, and a token either signs verifies under both. Then run `reencrypt` against a seeded database with C2's keys and assert `audit(conn, new, fallbacks=(old,)).under_fallback == 0`. Then assert C3 opens every stored value and verifies C2-signed tokens. Repeat for RS256 with public-key fallbacks (no re-encryption step).

- [ ] **Step 2: Run it and see it pass.** If it fails, the failure points at a task above; fix that task's code, not this test.

- [ ] **Step 3: Change the spec's status line** to "Status: implemented in `<branch>`; user-facing docs pending."

- [ ] **Step 4: Run the full verification:** `make format_backend`, `make lint`, `uv run pytest src/backend/tests/unit/services/auth src/backend/tests/unit/services/secrets src/backend/tests/unit/cli src/backend/tests/unit/test_sso_secrets.py src/backend/tests/unit/test_cli_preflight.py src/backend/tests/integration/cli/test_secrets_rotation.py -v`, and the lfx settings tests. Record the exact counts for the PR's Verification section.

- [ ] **Step 5: Commit** with message `test(secrets): cover a full rolling key rotation`.
