# Zero-downtime key rotation

Design for rotating Langflow's encryption key and token-signing key while Langflow keeps serving.
Status: implemented in `feat/zero-downtime-key-rotation`; user-facing docs pending.

## Intent

Operators need to rotate keys for two reasons:

- **Scheduled rotation.** A policy requires a new key every so often. Nothing is wrong, so nobody should notice: no outage, no lost credentials, no forced sign-in.
- **Leak response.** A key may have leaked. Every existing session must end right away, and tokens forged with the leaked key must not work. Stored credentials must stay readable until they are re-encrypted, so the response does not cause an outage of its own.

Today both need downtime. Every process holds exactly one encryption key and one token key, so a change is a hard cutover: stop every process, run `langflow secrets rotate`, set the new key, restart, and everyone signs in again.

## Goals

- Rotate `LANGFLOW_SECRET_KEY` with only rolling restarts and one online re-encryption run.
- Rotate the RS256/RS512 `LANGFLOW_PRIVATE_KEY` with only rolling restarts.
- In a scheduled rotation, keep every session that is still within its refresh window signed in.
- In a leak response, end every session on every process at once, and make tokens forged with the leaked key fail.
- Give the operator one command that says whether any stored value still depends on the old key.
- Keep every step scriptable, so the Kubernetes operator can run it.

## Non-goals

- Rotating keys that are generated automatically into `CONFIG_DIR` for a single local process. Such an install has no downtime to avoid; the offline command still covers it.
- Reloading keys without a restart.
- Switching `LANGFLOW_ALGORITHM` (for example HS256 to RS256) without signing everyone out. Every key stays bound to the configured algorithm.
- Giving HS256 token signing its own key, separate from the encryption key. RS256 already separates them.
- Publishing public keys for outside services (a JWKS endpoint). The runbook covers outside verifiers by hand. Key IDs for RSA keys use the standard thumbprint, so an endpoint can come later without changing tokens.
- Revoking and reissuing Langflow-issued secrets in bulk after a leak. The runbook tells operators what to revoke with existing tools.
- Changing `decrypt_api_key`'s habit of returning an empty string when no key opens a value. That behavior has many callers; this design only improves what gets logged.
- Rotating provider credentials stored in Langflow. Langflow can't do that for the operator.
- `CACHE_SIGNING_KEY` and the filesystem namespace pepper. Both are separate from the secret key. A new cache key turns old cache entries into misses, which is already safe.

## Anti-goals

The design fails, even if rotation completes, if any of these happen:

- A stored value becomes unreadable and nothing reports it.
- A fallback key is ever used to encrypt a value or sign a token.
- After a leak response starts, an existing session or a token forged with the leaked key still works.
- The stored ciphertext format changes.
- The existing offline `langflow secrets rotate` command changes behavior.

## Constraints

- Several API replicas, background workers, and trigger listeners share one database. They restart one at a time during a rolling update, so for a while different processes run different configurations.
- PostgreSQL and SQLite are both supported. SQLite deployments can still have several worker processes.
- `folder.auth_settings` and `mcp_server.config` are `JSON` columns. `job.job_metadata` is `JSONB` on PostgreSQL and `JSON` elsewhere. PostgreSQL can't compare `JSON` values with `=`, but it stores `JSON` text verbatim and renders `JSONB` text deterministically, so `CAST(column AS TEXT)` can be compared. SQLite stores all of them as text.
- Enterprise installs add encrypted tables through the `langflow.secret_rotation` entry point (`RotationParticipant` in `services/secrets/rotation.py`). The offline command refuses to run when enterprise tables exist without their participant. The online command must keep that guarantee.
- Encryption already goes through few places, which keeps the change small:
  - `get_fernet` (encrypt) and `get_fernet_for_decryption` (decrypt) in `services/auth/utils.py`. Every Fernet value goes through these, including background job request overrides.
  - `_master_key` and `_derive_key` in `services/database/models/auth/sso_secret.py`, for the SSO client secret (HKDF plus AES-GCM).
- Signing with the secret key happens in two places:
  - JWTs: signed in `AuthService.create_token`, verified in `AuthService._authenticate_with_token`, `AuthService.create_refresh_token`, and `refresh_tokens.revoke_refresh_token`. All three get their key from `get_jwt_verification_key`.
  - Maintenance-task headers: an HMAC built and checked by `_signature` in `services/task/maintenance.py`.
- `_authenticate_with_token` maps PyJWT's `ExpiredSignatureError` to `TokenExpiredError` and any other `InvalidTokenError` to `AuthInvalidTokenError`. The external-auth fallback in `get_current_user` relies on those two. `create_refresh_token` and `revoke_refresh_token` also catch `InvalidTokenError`. New verification code must raise only PyJWT exceptions.
- Native tokens carry a `session_version` claim that must equal `user.session_version`. A token with no claim compares as `None == None`. Before this change the column stayed `NULL` until the user changed their password, so a token forged with a leaked HS256 key, with no `session_version` claim, passed for most users. Now a new user gets a random value when the row is created. A row created earlier keeps `NULL` until the user changes their password or an operator runs `sign-out-all`, and a forged token with no claim still passes for that user until then.
- API keys are found by an unkeyed SHA-256 hash (`api_key/crud.py:hash_api_key`). Legacy keys that have no stored hash still authenticate by decrypting `apikey.api_key`, which the re-encryption covers.
- The settings validator writes an environment-supplied `LANGFLOW_SECRET_KEY` into `CONFIG_DIR/secret_key`, and RSA keys into `CONFIG_DIR/private_key.pem`. A process that shares `CONFIG_DIR` but gets no key from its environment picks up whatever another process last wrote.
- `ensure_fernet_key` lives in `langflow` (`services/auth/utils.py`). `AuthSettings` lives in `lfx` and can't import it.
- `pydantic-settings` parses a `list[str]` field from the environment as JSON, not as a comma-separated string. `AuthSettings` does not use the comma-splitting source that `Settings` uses.
- Refreshing a session issues a new access token and a new refresh token. Sessions in use therefore move onto the new signing key by themselves within one refresh cycle.

## Approaches considered

**A. Fallback keys plus an online re-encryption command (chosen).** Processes accept a list of fallback keys that can decrypt data and verify signatures but never encrypt or sign. Configuration changes ship as rolling restarts. A CLI command re-encrypts values held under fallback keys while Langflow serves. An extended audit says when nothing remains under a fallback key. This is the smallest change, it keeps the stored format, and each step maps onto one operator action. Django's `SECRET_KEY_FALLBACKS` works the same way.

**B. Langflow re-encrypts on its own.** Same fallback keys, but a background task in each process finds old-key values and re-encrypts them under a database lock. The operator does less, but every replica gains a long-running writer. The app would also need new state to tell a key staged for the next rotation from a key being retired. Failures would be harder to see. Rejected.

**C. A key ID in every stored value.** Each value would carry its key's ID (for example `lf:v2:<key-id>:<ciphertext>`), and keys would load from a directory that reloads without a restart. This gives exact per-key counts without trying keys, but it changes the stored format everywhere. Eighteen places in six files recognize encrypted values by their `gAAAA` prefix, and the offline tools and enterprise participants would change too. Trying two or three keys costs microseconds, so the gain is small. Rejected.

Eric chose A on 2026-12-09. Review then replaced the planned `LANGFLOW_ACCEPT_FALLBACK_SIGNATURES` switch with a sign-out command (see the leak runbook), also approved by Eric on 2026-12-09.

## Design

### Terms

- **Active key**: the key that encrypts new values and signs new tokens. It is `LANGFLOW_SECRET_KEY` and, for RS256/RS512, `LANGFLOW_PRIVATE_KEY`.
- **Fallback key**: a key that can decrypt stored values and verify signatures. It never encrypts or signs.
- **Keyring**: the active key plus its fallback keys, as one process sees them.
- **Key ID**: a short, non-secret identifier of a key.

### Settings

Both new settings go in `AuthSettings` (`src/lfx/src/lfx/services/settings/auth.py`).

| Setting | Format, default | Meaning |
|---|---|---|
| `LANGFLOW_SECRET_KEY_FALLBACKS` | Comma-separated keys; empty | Fallback keys for the secret key. They decrypt stored values and verify HS256 tokens and maintenance-task signatures. |
| `LANGFLOW_PUBLIC_KEY_FALLBACKS` | One or more PEM public keys, concatenated; empty | Fallback keys that verify RS256/RS512 tokens. |

Declare `SECRET_KEY_FALLBACKS` as a `SecretStr` and `PUBLIC_KEY_FALLBACKS` as a `str`, and split them in the keyring. Don't use a `list[str]` type, because of how `pydantic-settings` parses lists.

Validation runs when the keyring is first built during startup, in `langflow`, because it needs `ensure_fernet_key`. Both startup paths run it: the API's service setup and the trigger listener's boot. The process refuses to start on any error:

- Empty entries in the comma-separated list are ignored, so a trailing comma is harmless.
- Each secret fallback must build a Fernet key through `ensure_fernet_key`.
- A secret fallback equal to the active key is an error.
- Each public-key fallback must parse as an RSA public key. One equal to the active public key is an error.
- When `LANGFLOW_ALGORITHM` is HS256 and `LANGFLOW_PUBLIC_KEY_FALLBACKS` is set, log a warning and ignore it.

`cli/preflight.py` runs the same validation. Its fix hint names the variable that failed, `LANGFLOW_SECRET_KEY_FALLBACKS` or `LANGFLOW_PUBLIC_KEY_FALLBACKS`, or both when the error doesn't say.

Fallback keys come from the environment (or the settings `.env` file) only. They are never written to `CONFIG_DIR`, unlike the active key.

A key that contains a comma can't be listed as a fallback. Generated keys (`secrets.token_urlsafe`, `Fernet.generate_key`) never contain commas. Document this rather than adding an escape syntax.

At startup, each process logs one INFO line naming its active key ID and its fallback key IDs. Operators can check from logs which configuration each process runs.

### Key IDs

- **Secret keys:** the first 16 hex characters of HMAC-SHA256 over the key string with the context `b"langflow/keyring/key-id/v1"`. This context is separate from the receipt fingerprint's.
- **RSA keys:** the RFC 7638 JWK thumbprint of the public key (base64url SHA-256 of the canonical JWK). This is the usual `kid` for published RSA keys, so a JWKS endpoint can be added later without changing existing tokens.

Key IDs are not secret. They appear in logs, token headers, and command output. For HS256, anyone holding a token can already test guesses of the secret against its signature, so the ID reveals nothing new.

`langflow secrets key-id --key-env NAME` prints the ID of the secret key in the named environment variable, so a script can compute the new key's ID before using it.

### The keyring module

Add `src/backend/base/langflow/services/auth/keyring.py`. It owns every use of the secret key and the RS256 keys, so no other module reads `SECRET_KEY` or `PRIVATE_KEY` to encrypt, decrypt, sign, or verify.

It provides:

- `secret_key_id(key: str) -> str` and `rsa_key_id(public_key_pem: str) -> str`.
- `encryptor(settings) -> Fernet`: the active key only.
- `decryptor(settings) -> MultiFernet`: the active key first, then each fallback in order. Each key shorter than 32 characters is followed by its pre-1.10.1 legacy key, as `get_fernet_for_decryption` does today for the active key.
- `secret_keys(settings) -> tuple[str, ...]`: the active secret key first, then the fallbacks. The SSO envelope derives its HKDF key from each in turn, and the maintenance-task signature checks against each in turn.
- `sign_jwt(settings, payload) -> str`: signs with the active key and the configured algorithm, and sets the `kid` header to the active key's ID.
- `verify_jwt(settings, token, **decode_options) -> dict`: described below.

Existing functions keep their signatures and delegate:

- `get_fernet` returns `encryptor(settings)`.
- `get_fernet_for_decryption` returns `decryptor(settings)`.
- `get_jwt_signing_key` and `get_jwt_verification_key` keep returning the active key's material only. Langflow calls them only through the keyring (`sign_jwt` and `verify_jwt`) and for the check that the active key is configured before a token is verified. Add a docstring note that code verifying through them accepts only the active key, and should call `verify_jwt` instead.
- `sso_secret.encrypt_sso_client_secret` encrypts with the active derived key. `decrypt_sso_client_secret` tries each derived key in order and raises `SSOSecretError` only if none opens the envelope.
- `maintenance._signature` signs with the active key. `verified_task_caller` accepts a signature made with any key in the verification list, compared in constant time.
- `decrypt_api_key`, when no key opens a value, logs how many keys were tried and their key IDs instead of the current "SECRET_KEY mismatch" wording. It still returns an empty string.

### Token verification

`verify_jwt` replaces the direct `jwt.decode` calls in `_authenticate_with_token`, `create_refresh_token`, and `revoke_refresh_token`. Callers pass their existing decode options (`require`, `verify_exp`), and their exception handling stays as it is.

1. Build the verification list: the active key first, then the fallbacks. For HS256 these are the secret key and the secret fallbacks. For RS256/RS512 they are the derived active public key and the public-key fallbacks.
2. Read the token header without verifying anything (`jwt.get_unverified_header`). A malformed header raises PyJWT's `DecodeError`, as today.
3. If the header has a `kid` that is not a string, raise `jwt.DecodeError`.
4. If the token has a `kid`, verify only with the key that has that ID. If no listed key has it, raise `jwt.InvalidSignatureError` and log at DEBUG. This is ordinary traffic: tokens from an external identity provider carry their own `kid` and reach the native check first.
5. If the token has no `kid`, it was issued before this change. Try each listed key in order. Move to the next key only on `InvalidSignatureError`. Any other error, such as an expired token, is raised as it is, because the signature already verified. If every key fails, raise `InvalidSignatureError`.
6. Always pass `algorithms=[settings.auth_settings.ALGORITHM]`. Never give an RSA public key to an HMAC algorithm.

A token signed by a fallback key is accepted. Its next refresh returns tokens signed with the active key.

### Auth plugins

The keyring functions are the supported way to sign and verify Langflow's own tokens. An auth service plugin that overrides `create_token` or `_authenticate_with_token`, or verifies through `get_jwt_verification_key`, accepts only the active key, so it signs everyone out at the switch step. Whether the enterprise auth service does this is unverified, because its code is not in this repository. Checking it is a follow-up.

### Ending every session: `langflow secrets sign-out-all`

```bash
langflow secrets sign-out-all [--database-url-env LANGFLOW_MIGRATION_TARGET_URL]
```

It sets `user.session_version` to a fresh `secrets.token_urlsafe(32)` for every user, in one transaction. It is the same change a password change makes for one user. Every process checks `session_version` against the database on each request, so every access and refresh token stops working at once, on every process, with no restart. A token forged with a leaked key now needs that user's new random value. The security notes say who can still learn it.

It prints the number of users it updated and nothing else. API keys are not affected.

### Re-encrypting while Langflow serves: `langflow secrets reencrypt`

This is a new subcommand, not a mode of `rotate`. The two share no required options: `rotate` takes explicit old and new keys, a backup, and an attestation that writers are stopped, while `reencrypt` reads the keyring Langflow runs with.

```bash
langflow secrets reencrypt \
  --expect-active-key-id <id> \
  --expect-fallback-key-id <id> [--expect-fallback-key-id <id> ...] \
  [--key-env LANGFLOW_SECRET_KEY] \
  [--fallback-keys-env LANGFLOW_SECRET_KEY_FALLBACKS] \
  [--database-url-env LANGFLOW_MIGRATION_TARGET_URL] \
  [--batch-size 200]
```

- `--expect-active-key-id` is required. The command refuses to run unless the key in `--key-env` has that ID. This guards against running it from an environment still on the stage configuration, which would move every value back under the old key.
- `--expect-fallback-key-id` is required, once for each fallback key. The command refuses to run unless the IDs of the keys in `--fallback-keys-env` are exactly the IDs given, in any order. This guards against running it with a fallback list that differs from the one the processes run with, such as one missing the old key. The refusal names the expected and the actual IDs. IDs are not secret.
- The command refuses to run when the variable that `--fallback-keys-env` names is unset or lists no key, because every value under the old key would then look unreadable, and the run would exit 0 with those values still under the old key.
- These checks run in this order, before the command reads or writes the database: the active key ID, then the presence and validity of the fallback keys, then the fallback key IDs, then the participants.
- Key material comes only from named environment variables, as in the existing `secrets` commands.

Running it before every process has the switch configuration is harmless. After the stage step, every process can read values under the new key. It just leaves the job unfinished, and the audit before retirement catches that.

What it does:

1. Load participants. Refuse to run if any installed participant does not declare `supports_online_reencrypt = True`. Add that attribute to the `RotationParticipant` protocol and read it with `getattr(..., False)`, so existing participants are refused until they opt in. The offline `preflight` and `prepare` hooks are not called. Old values stay readable throughout, so there is no external state to invalidate.
2. Walk every location in the inventory the offline command uses (`LOCATIONS` plus participant locations). Reuse the existing selectors and JSON-path handling.
3. Process each table in batches ordered by primary key. Read each batch outside any write transaction, and write each changed row in its own short transaction. Read each row's primary key and its value as text (`CAST(column AS TEXT)` for JSON and JSONB columns). For each value, find which key opens it:
   - Active key: leave it.
   - A fallback: encrypt it with the active key, then write it with `UPDATE ... WHERE pk = :id AND CAST(column AS TEXT) = :as_read`. If no row matches, an app process changed it in the meantime. Count a miss and move on.
   - No key: leave it, and record a finding with the table, column, and row ID only, as the audit does today.
4. Repeat whole passes until a pass changes nothing and misses nothing, up to three passes. Another pass is also needed when an app process reads a JSON value, changes one field, and writes the whole value back with another field still under the old key.
5. Run the audit described below and print its report. Exit 0 when no value remains under a fallback key, and 1 otherwise. Unreadable values are listed in the report but don't change the exit code: removing a fallback can't make them less readable.

No locks are held across rows, and an app write is never overwritten. Running two copies at once is safe: one copy's update simply misses where the other already wrote. A run that fails partway keeps every row it already wrote, and running it again is safe; its error message says so.

The command never prints key material or values, and it sanitizes driver and plugin errors the way the offline command does. It writes no `secret_rotation` receipt. Nothing reads receipts, and an online run can't promise what an offline receipt promises, because writers keep running afterward.

### Audit by key

Extend `langflow secrets audit`:

- New option `--fallback-keys-env`, default `LANGFLOW_SECRET_KEY_FALLBACKS`. Without `--require-active`, when the variable is unset or empty, the audit keeps today's exit codes and output fields. With `--require-active`, it refuses to run, as described below.
- The report adds `active_key_id`; `by_key`, a map from key ID to the number of values that key opens; and `under_fallback`, the total opened by fallback keys.
- New flag `--require-active` changes the exit rule: exit 1 when `under_fallback` is greater than zero, and 0 otherwise, whether or not some values are unreadable. Unreadable values are still listed. This is the gate before a fallback key is removed. It refuses to run when the variable that `--fallback-keys-env` names is unset or lists no key, because values under the old key would then count as unreadable and the gate would pass.
- `--require-active` requires `--expect-active-key-id` and `--expect-fallback-key-id`, with the same refusals as `reencrypt`. Without either option, the command exits with a usage error (exit code 2).
- Without `--require-active`, both options are optional. When given, they are still checked, with the same refusals.
- Without `--require-active`, any unreadable value still makes it exit 1, as today.

`services/secrets/crypto.py` gets `decrypt_with_keys(encrypted, keys) -> tuple[str, int]`, returning the plaintext and the index of the key that opened it, plus an SSO equivalent. `_scan` uses them.

### Other places that read the secret key

- `cli/integrity.py` (credentials check): count values a fallback opens as readable, and report how many there are.
- `cli/migration_preflight.py`: `_settings_with_key` builds the target's settings with no fallback keys, so the target-key check tries only the key the target will receive.
- Instance migration (`api/v1/migration.py`): refuse to start while any stored value is under a fallback key, reusing the audit scan. Configured fallbacks alone don't block it, so a migration can run during the waiting period of a scheduled rotation.

### Rotation runbooks

Each step is one configuration change applied to every API, worker, and listener process through a rolling restart, except the commands.

**Preconditions for every runbook:**

- Every process gets its keys from its environment (or the same settings source), so no process depends on a `CONFIG_DIR/secret_key` or `private_key.pem` file another process wrote.
- Every process runs a Langflow version with fallback support. Don't downgrade during a rotation.

**Key IDs.** The commands below name keys by ID (`<new id>`, `<old id>`). Read the IDs from each process's startup INFO line, which names its active key ID and its fallback key IDs, or print one with `langflow secrets key-id --key-env NAME`, where `NAME` is the environment variable that holds the key.

**Scheduled rotation of `LANGFLOW_SECRET_KEY`:**

1. **Stage.** Generate the new key. Set `LANGFLOW_SECRET_KEY_FALLBACKS=<new>` and keep `LANGFLOW_SECRET_KEY=<old>`. After this rollout, every process can read values and verify tokens made with the new key, though nothing makes them yet.
2. **Switch.** Set `LANGFLOW_SECRET_KEY=<new>` and `LANGFLOW_SECRET_KEY_FALLBACKS=<old>`. During this rollout, processes on either configuration read what the other writes and accept the other's tokens.
3. **Re-encrypt.** After the switch rollout finishes, run `langflow secrets reencrypt --expect-active-key-id <new id> --expect-fallback-key-id <old id>`.
4. **Retire.** After the last process switches, wait out the longer of the access-token and refresh-token lifetimes (`LANGFLOW_ACCESS_TOKEN_EXPIRE_SECONDS`, 1 hour by default, and `LANGFLOW_REFRESH_TOKEN_EXPIRE_SECONDS`, 7 days by default), using the longest value any process has used. Then every old-key token has expired and active sessions have refreshed onto the new key. Right before the change, run `langflow secrets audit --require-active --expect-active-key-id <new id> --expect-fallback-key-id <old id>`. If it passes, remove `LANGFLOW_SECRET_KEY_FALLBACKS`. After the rollout, run `langflow secrets audit` once more to catch an old value written back late.
5. **Keep the old key until the last audit passes.** Keep the retired key on hand, stored as carefully as before, until the plain `langflow secrets audit` after retirement passes. A value written back late under the old key opens only with that key.

The audit gate covers stored values only. The token wait is a timer the operator keeps from the switch.

Step 1 lets a process still on the old configuration read what an updated process writes during step 2. Skipping it causes errors for the length of the step 2 rollout. It also makes rolling back step 2 safe.

**Scheduled rotation of `LANGFLOW_PRIVATE_KEY` (RS256/RS512):** the same steps with `LANGFLOW_PUBLIC_KEY_FALLBACKS` in place of the secret fallbacks: stage the new public key, switch to the new private key with the old public key as a fallback, skip step 3, and remove the fallback after the same wait as step 4. Give any outside service that verifies Langflow tokens the new public key at the stage step, and remove the old one at retirement. This can run alongside a secret-key rotation.

**Leak response for `LANGFLOW_SECRET_KEY`:**

1. **Sign everyone out.** Run `langflow secrets sign-out-all`. Every session ends at once, and a token forged without the user's new `session_version` fails.
2. **Stage** as above.
3. **Switch** as above.
4. **Re-encrypt** as above.
5. **Retire** as soon as `langflow secrets audit --require-active --expect-active-key-id <new id> --expect-fallback-key-id <old id>` passes. There is no waiting period. After the rollout, run `langflow secrets audit` once more, as above.
6. **Keep the old key until the last audit passes**, as above.
7. **Revoke what Langflow issued, if the database or a backup may also be exposed.** Anyone with the old key and such a copy can decrypt every user's Langflow API keys (`apikey.api_key`), trigger signing secrets, and MCP project API keys (`folder.auth_settings`), and those keep working after rotation. Revoke and reissue them with the existing per-key tools.
8. **Rotate provider credentials** stored in Langflow, at each provider, for the same reason.

**Leak response for `LANGFLOW_PRIVATE_KEY`:** sign everyone out, stage the new public key, then switch to the new private key without listing the old public key as a fallback. Update outside verifiers at the switch.

### What stays the same

- The stored ciphertext format.
- The offline `langflow secrets audit` (without fallbacks) and `langflow secrets rotate`, the `secret_rotation` table, and the legacy `scripts/migrate_secret_key.py`.
- The offline audit's exit codes and the rest of its output. One count changes: it now counts every readable value, even in a row that also holds an unreadable one.
- API key authentication.
- Tokens issued before this change. They have no `kid` and verify by trying keys.

### Security notes

- Fallback keys are as sensitive as the active key. Store and pass them the same way.
- A fallback key keeps verifying tokens until it is removed. In a scheduled rotation that is the point. In a leak response, the leaked key keeps verifying tokens until retirement, so `sign-out-all` narrows what a forger can do but does not end it:
  - After `sign-out-all`, every user has a new random `session_version`, and every user created later gets one when the row is created. A token forged with the leaked key and no `session_version` claim fails for every user.
  - A forged token that carries a user's current `session_version` still works until the leaked key is removed. That value is not secret: every access and refresh token Langflow issues to the user carries it in readable form, and anyone who can read the database can see it. Retire the leaked key as soon as the audit allows.
- Removing a fallback key while values remain under it makes those values unreadable. The `--require-active` audit is the guard. Run it right before removal, and the plain audit once after.
- A fallback key never encrypts or signs. Tests enforce this.

## Testing

The builder should cover at least:

- Keyring: encryption uses only the active key. Decryption opens values under the active key, under each fallback, and under the legacy short-key derivation of each. A value under an unknown key fails.
- Settings validation for each rule above, at startup and in `cli/preflight.py`. Both startup paths, the API and the trigger listener, refuse to start when the check fails. The preflight hint names the variable that failed.
- Tokens: with and without `kid`; signed by a fallback and accepted; unknown `kid` raises `InvalidSignatureError` and falls through to external auth; non-string `kid` raises `DecodeError`; an expired token signed by a fallback reports expiry; RS256 with public-key fallbacks; refreshing a fallback-signed token returns tokens with the active `kid`; the RSA `kid` matches the RFC 7638 thumbprint.
- SSO secret and maintenance signature under a fallback key. `decrypt_api_key` opens a value whose key is configured only as a fallback. Maintenance headers are signed with the active key.
- `sign-out-all`: existing access and refresh tokens fail afterward; a token forged without `session_version` fails; API keys still work.
- New users: every new row has a random `session_version`, whether created through the users API or at setup; a token forged without the claim fails for a new user without `sign-out-all`; login, refresh, and `whoami` still work; no response includes the value.
- `secrets key-id` output matches the startup log line.
- `secrets audit`: `active_key_id`, `by_key`, `under_fallback`, `--require-active` exit codes with and without unreadable values, the `--expect-active-key-id` and `--expect-fallback-key-id` refusals, the usage error when `--require-active` lacks either, and unchanged output without fallbacks.
- `secrets reencrypt` on PostgreSQL and SQLite: values move to the active key; running it twice changes nothing; unreadable values are reported and left alone; a participant without `supports_online_reencrypt` stops the run; the active and fallback key-ID refusals, including fallback IDs given in any order; a concurrent app write causes a miss, not an overwrite; a stale write-back of an old value is fixed by the next pass; a run that fails partway keeps the rows it already wrote, and a second run finishes the job.
- `secrets audit` and `secrets reencrypt` on a SQLite database holding the app's `user` table, with its expression index, raise no SQLAlchemy warning.
- Migration preflight: a value under a fallback fails the target-key check.
- A rolling-rotation test: two settings objects standing in for a process before and after each step, sharing one database. At every step, each can read every value and verify every token the other produced.

## Left to the builder

- Default batch size and the pass limit.
- Exact log and error wording, within the rules above.
- Whether to cache built `Fernet` and `MultiFernet` objects. Building them per call matches today's behavior.
- Where in startup the keyring is first built and logged.
- Whether `sign-out-all` also deletes rows in the refresh-session table. The `session_version` check already blocks them.

## Follow-ups

- The Kubernetes operator runs the runbooks, using rollout status between steps and `secrets audit --require-active` as the data gate.
- Check whether the enterprise auth service signs or verifies tokens outside the keyring, and route it through `sign_jwt` and `verify_jwt` if so.
- Enterprise participants declare `supports_online_reencrypt` once they are confirmed safe online.
- A bulk command to revoke and reissue Langflow-issued secrets after a leak.
- A JWKS endpoint publishing active and fallback public keys, coordinated with the enterprise signer's endpoint.
- User-facing docs for the new settings, commands, and runbooks, for the docs writer to review. The auth page also links to a `SECURITY.md` section on rotation that no longer exists.
- Switching `LANGFLOW_ALGORITHM` without signing everyone out.
