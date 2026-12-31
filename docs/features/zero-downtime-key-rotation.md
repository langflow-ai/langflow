# Zero-downtime key rotation

Design for rotating Langflow's encryption key and token-signing key while Langflow keeps serving.
The keyring supports rolling restarts and operator-run re-encryption. The deployment controls the schedule, confirms that every reader has loaded the next key, and retains the audit output. This version derives keys directly from configured roots. It has no database of wrapped data keys or automatic promotion across replicas.

## Intent

Operators need to rotate keys for two reasons:

- **Scheduled rotation.** A policy requires a new key every so often. Nothing is wrong, so nobody should notice: no outage, no lost credentials, no forced sign-in.
- **Leak response.** A key may have leaked. Every existing session must end right away, and tokens forged with the leaked key must not work. Stored credentials must stay readable until they are re-encrypted, so the response does not cause an outage of its own.

Today both need downtime. Every process holds exactly one encryption key and one token key, so a change is a hard cutover: stop every process, run `langflow secrets rotate`, set the new key, restart, and everyone signs in again.

Three more goals were added on 2026-12-14:

- **256-bit encryption.** Fernet, which encrypts every stored credential except the SSO client secret, uses AES-128 and has no 256-bit mode.
- **One key per operation.** `LANGFLOW_SECRET_KEY` is used directly for three operations: encrypting stored credentials, signing HS256 tokens, and signing maintenance-task headers.
- **Move away from Fernet.**

Meeting them takes a second stored format and a key for each operation. The keyring and the online re-encryption command built for rotation are what make those changes safe to roll out.

## Goals

- Rotate `LANGFLOW_SECRET_KEY` with only rolling restarts and one online re-encryption run.
- Rotate the RS256/RS512 `LANGFLOW_PRIVATE_KEY` with only rolling restarts.
- In a scheduled rotation, keep every session that is still within its refresh window signed in.
- In a leak response, end every session on every process at once, and make tokens forged with the leaked key fail.
- Give the operator one command that says whether any stored value still depends on the old key.
- Keep every step scriptable, so the Kubernetes operator can run it.
- Encrypt every newly written credential with AES-256 by default.
- Convert existing values to AES-256 while Langflow serves, with or without a key rotation.
- Give the operator one command that proves no stored value remains in the 128-bit format.
- Use each key for one operation. `LANGFLOW_SECRET_KEY` becomes a root key that only derives the key for each operation.
- Make Fernet a deprecated format: still read, and written only during a rolling upgrade or before a downgrade.
- Upgrade to this version with rolling restarts, with no forced sign-in and no unreadable value.

## Non-goals

- Rotating keys that are generated automatically into `CONFIG_DIR` for a single local process. Such an install has no downtime to avoid; the offline command still covers it.
- Reloading keys without a restart.
- Switching `LANGFLOW_ALGORITHM` (for example HS256 to RS256) without signing everyone out. Every key stays bound to the configured algorithm.
- A separately configured key for every operation. Each operation's key is derived from `LANGFLOW_SECRET_KEY`, so one secret is enough to set and to rotate. The one exception is the optional token-signing key.
- Publishing public keys for outside services (a JWKS endpoint). The runbook covers outside verifiers by hand. Key IDs for RSA keys use the standard thumbprint, so an endpoint can come later without changing tokens.
- Revoking and reissuing Langflow-issued secrets in bulk after a leak. The runbook tells operators what to revoke with existing tools.
- Rotating provider credentials stored in Langflow. Langflow can't do that for the operator.
- `CACHE_SIGNING_KEY` and the filesystem namespace pepper. Both are separate from the secret key. A new cache key turns old cache entries into misses, which is already safe.
- Changing the token algorithms. HS256, RS256, and RS512 sign tokens; they don't encrypt them, so the 256-bit requirement doesn't reach them. HS256 gets its own derived key, and RS256 and RS512 already have one.
- Removing Fernet. It stays readable so existing values open after an upgrade, and writable for a rolling upgrade and before a downgrade. Removing it, and a mode that refuses every legacy use, belong in a later release.
- An encryption-provider interface, an external KMS, envelope encryption, a rotation coordinator, and rotation on a schedule. They remain options for the wider work, and none is selected. This design builds the local keyring they would sit on. See [Scope of this design](#scope-of-this-design).
- Changing key IDs and fingerprints. They are one-way identifiers of the secret key, not keys.
- Changing the SSO client secret's envelope. It already has its own derived AES-256-GCM key.

## Anti-goals

The design fails, even if rotation completes, if any of these happen:

- A stored value becomes unreadable and nothing reports it.
- A fallback key is ever used to encrypt a value or sign a token.
- After a leak response starts, an existing session or a token forged with the leaked key still works.
- A value stored before the upgrade stops being readable, or needs a migration step before an upgraded process can serve.
- A process writes a value, or signs a token, that a process the runbook allows beside it can't read or verify.
- A derived key is used for a second operation, or new code uses `LANGFLOW_SECRET_KEY` directly.
- The existing offline `langflow secrets rotate` command changes behavior, apart from reading both formats. Unless told otherwise, it keeps each value in the format it had.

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
- Fernet is AES-128-CBC with HMAC-SHA256 and has no 256-bit mode. The `cryptography` package Langflow already depends on provides AES-256-GCM, which the SSO client secret already uses.
- A Langflow version without this change treats any stored value that does not start with `gAAAAA` as plaintext. Given an AES-256 value, `decrypt_api_key` returns the ciphertext itself, and the caller sends it to the provider as if it were the credential. So an older process must never run beside a process that writes AES-256.
- `get_fernet` and `get_fernet_for_decryption` return an object, and callers call `encrypt` and `decrypt` on it: `AuthService.encrypt_api_key`, `AuthService.decrypt_api_key`, and the background job request overrides in `services/background_execution/service.py`. No caller uses Fernet's timestamp, `ttl`, or any other method.
- Eighteen lines in six files recognize a stored value as encrypted by its `gAAAAA` prefix: `cli/integrity.py`, `services/variable/service.py`, `services/auth/service.py`, `services/auth/mcp_encryption.py`, `services/secrets/rotation.py`, and one historical Alembic migration. `looks_like_fernet_token` in `services/secrets/crypto.py` does the same by structure.
- Background jobs label their encrypted request overrides with `request_overrides_format: "fernet-json-v1"`, and the rotation inventory refuses any other label.
- `scripts/migrate_secret_key.py` and the offline and online commands all encrypt and decrypt through the explicit-key helpers in `services/secrets/crypto.py`.
- Released Langflow versions sign HS256 tokens with the secret key itself and set no `kid` header. They ignore a `kid` they are given. The `kid` header is new in this pull request, so no released token carries one.
- Released versions sign maintenance-task headers with the secret key itself (`maintenance._signature`). A header lives only as long as its queued task.
- PyJWT accepts raw bytes as an HS256 key.

## Approaches considered

**A. Fallback keys plus an online re-encryption command (chosen).** Processes accept a list of fallback keys that can decrypt data and verify signatures but never encrypt or sign. Configuration changes ship as rolling restarts. A CLI command re-encrypts values held under fallback keys while Langflow serves. An extended audit says when nothing remains under a fallback key. This is the smallest change, it keeps the stored format, and each step maps onto one operator action. Django's `SECRET_KEY_FALLBACKS` works the same way.

**B. Langflow re-encrypts on its own.** Same fallback keys, but a background task in each process finds old-key values and re-encrypts them under a database lock. The operator does less, but every replica gains a long-running writer. The app would also need new state to tell a key staged for the next rotation from a key being retired. Failures would be harder to see. Rejected.

**C. A key ID in every stored value.** Each value would carry its key's ID (for example `lf:v2:<key-id>:<ciphertext>`), and keys would load from a directory that reloads without a restart. This gives exact per-key counts without trying keys, but it changes the stored format everywhere. Eighteen places in six files recognize encrypted values by their `gAAAA` prefix, and the offline tools and enterprise participants would change too. Trying two or three keys costs microseconds, so the gain is small. Rejected on 2026-12-09 for the rotation work. The AES-256 work changes the stored format anyway, so it takes the key ID from this approach and leaves the reloading directory out.

Eric chose A on 2026-12-09. Review then replaced the planned `LANGFLOW_ACCEPT_FALLBACK_SIGNATURES` switch with a sign-out command (see the leak runbook), also approved by Eric on 2026-12-09.

### Requirements added on 2026-12-14

The 256-bit requirement removes the main reason C was rejected: the stored format has to change anyway. The design keeps approach A's keyring. The new format carries a version and the ID of its key, which is the part of C worth having now: the format is versioned, and adding the ID later would mean a third format. Eric chose to add this work to the same pull request as the rotation work.

**When an upgraded install starts using the new format and keys.** Three ways were considered.

- **At once, with no setting.** The simplest. During a rolling upgrade, though, a process still on the old version reads a new value as plaintext and sends ciphertext to a provider, and it rejects every new token. There is also no way back before a downgrade. Rejected.
- **A setting that defaults to the new behavior (chosen).** Reads accept old and new. One setting picks what is written and signed. An operator doing a rolling upgrade holds every process on the old behavior until all are upgraded. A new install meets the requirements with no configuration.
- **A setting that defaults to the old behavior.** The safest upgrade, but an install stays on 128-bit encryption and one shared key until someone opts in, and the default would have to flip in a later release. Rejected.

Eric chose the default-on setting on 2026-12-14.

**How each operation gets its own key.** Two ways were considered.

- **Derive each key from `LANGFLOW_SECRET_KEY` (chosen).** The secret key becomes a root key whose only job is to derive one key for each operation with HKDF and a label for that operation. Operators configure nothing new, and one rotation still rotates everything. This is the standard reading of key separation.
- **Configure each key separately.** One new setting for each operation, each with its own fallback list. It satisfies a reading that wants independently generated keys. Operators would manage three or four secrets, each with its own rotation. Rejected.

Eric chose derived keys on 2026-12-14.

**Separate lifecycles for encryption and token signing.** This goes beyond separate keys, and a weekly rotation is why it matters. A token-signing key derived from the secret key rotates whenever the secret key does, and the old secret key then can't be retired until every token it signed has expired, seven days by default. A weekly rotation would never finish retiring one key before the next rotation starts. So the design adds one optional setting, a token-signing key with its own fallback list. An install that sets it rotates the two on separate schedules. An install that doesn't still gets a separate derived key for each operation. RS256 and RS512 installs already have a separate key and lifecycle. This addition was proposed on 2026-12-14 as part of the wider work and is pending Eric's review.

**One setting or several.** A derived signing key has the same rolling-upgrade problem as the new format: an older process can't verify what a newer one signs. One mode setting therefore covers encryption, tokens, and maintenance headers, so an upgrade has one thing to hold and one thing to release.

## Design

### Terms

- **Active key**: the key that encrypts new values and signs new tokens. It is `LANGFLOW_SECRET_KEY` and, for RS256/RS512, `LANGFLOW_PRIVATE_KEY`.
- **Fallback key**: a key that can decrypt stored values and verify signatures. It never encrypts or signs.
- **Keyring**: the active key plus its fallback keys, as one process sees them.
- **Key ID**: a short, non-secret identifier of a key.
- **Root key**: a configured key that derived keys come from: the secret key, a secret key fallback, the token-signing key, or a token-signing fallback.
- **Derived key**: the key for one operation, computed from a root key and that operation's label.
- **Legacy use**: a use of a root key directly, as released versions do: a Fernet value, an HS256 token with no `kid`, or a maintenance-task signature made with the secret key itself.
- **Mode**: `derived` or `legacy`. It decides what a process writes and signs, never what it reads or verifies.

### Settings

Both new settings go in `AuthSettings` (`src/lfx/src/lfx/services/settings/auth.py`).

| Setting | Format, default | Meaning |
|---|---|---|
| `LANGFLOW_SECRET_KEY_FALLBACKS` | Comma-separated keys; empty | Fallback keys for the secret key. They decrypt stored values and verify HS256 tokens and maintenance-task signatures. |
| `LANGFLOW_PUBLIC_KEY_FALLBACKS` | One or more PEM public keys, concatenated; empty | Fallback keys that verify RS256/RS512 tokens. |

[Key separation](#key-separation) adds three more: `LANGFLOW_SECRET_KEY_MODE`, `LANGFLOW_TOKEN_SIGNING_KEY`, and `LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS`.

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

At startup, each process that runs either startup path logs one INFO line, from `keyring.check_and_log`. That covers the API server, `langflow worker` (which runs the API's service setup), and the trigger listener. A Celery worker runs neither path and logs no line. With HS256, the line reads:

```text
Secret keyring: mode <mode>; active key ID <id>; fallback key IDs: <ids>; token-signing active key ID <id>; token-signing fallback key IDs: <ids>
```

A list with no IDs reads `none`. With RS256 or RS512, the last two fields are `RSA signing active key ID <id>; RSA public fallback key IDs: <ids>`, and the active RSA ID reads `none` when `LANGFLOW_PUBLIC_KEY` is unset. Operators can check from logs which configuration each process runs.

### Key IDs

- **Secret keys:** the first 16 hex characters of HMAC-SHA256 over the key string with the context `b"langflow/keyring/key-id/v1"`. This context is separate from the receipt fingerprint's.
- **RSA keys:** the RFC 7638 JWK thumbprint of the public key (base64url SHA-256 of the canonical JWK). This is the usual `kid` for published RSA keys, so a JWKS endpoint can be added later without changing existing tokens.

Key IDs are not secret. They appear in logs, token headers, and command output. For HS256, anyone holding a token can already test guesses of the secret against its signature, so the ID reveals nothing new.

`langflow secrets key-id --key-env NAME` prints the ID of the secret key in the named environment variable, so a script can compute the new key's ID before using it. It reports the ID of the string in that shell, which can differ from the string a process holds. That is why the runbooks take the IDs they pass to `--expect-*` from the processes' startup lines.

### The keyring module

Add `src/backend/base/langflow/services/auth/keyring.py`. It owns every use of the secret key and the RS256 keys, so no other module reads `SECRET_KEY` or `PRIVATE_KEY` to encrypt, decrypt, sign, or verify.

It provides:

- `secret_key_id(key: str) -> str` and `rsa_key_id(public_key_pem: str) -> str`.
- `encryptor(settings)`: encrypts with the active key only, in the configured write format. See [Encryption format](#encryption-format) for what it returns.
- `decryptor(settings)`: opens a value in either format with the active key first, then each fallback in order. For Fernet values, each key shorter than 32 characters is followed by its pre-1.10.1 legacy key, as `get_fernet_for_decryption` does today for the active key.
- `secret_keys(settings) -> tuple[str, ...]`: the active secret key first, then the fallbacks. The SSO envelope derives its HKDF key from each in turn, and the maintenance-task signature checks against each in turn.
- `derive_key(root, purpose) -> bytes` and the roots that sign and verify HS256 tokens, as [Key separation](#key-separation) describes.
- `sign_jwt(settings, payload) -> str`: signs with the active key and the configured algorithm, and sets the `kid` header to the active key's ID. For HS256 in `derived` mode, it signs with the token-signing key derived from the active root, and the `kid` is that root's ID. For HS256 in `legacy` mode, it signs with the secret key itself and sets no `kid`.
- `verify_jwt(settings, token, **decode_options) -> dict`: described below.

Existing functions keep their signatures and delegate:

- `get_fernet` returns `encryptor(settings)`.
- `get_fernet_for_decryption` returns `decryptor(settings)`.
- `get_jwt_signing_key` and `get_jwt_verification_key` keep returning the active key's material only. Langflow calls them only through the keyring (`sign_jwt` and `verify_jwt`) and for the check that the active key is configured before a token is verified. Add a docstring note that code verifying through them accepts only the active key, and should call `verify_jwt` instead.
- `sso_secret.encrypt_sso_client_secret` encrypts with the active derived key. `decrypt_sso_client_secret` tries each derived key in order and raises `SSOSecretError` only if none opens the envelope.
- `maintenance_task_headers` signs with the active secret key's derived maintenance key in `derived` mode, and with the secret key itself in `legacy` mode. `verified_task_caller` accepts a signature made with either of those, for the active secret key or any fallback, compared in constant time.
- `decrypt_api_key` raises `InvalidToken` when encrypted data cannot be read. It logs key IDs and increments `langflow_secret_decryption_failures_total` with a fixed reason. Plaintext and absent values keep their previous behavior.

### Key separation

`LANGFLOW_SECRET_KEY` is a root key. Its job is to derive one key for each operation. No new code uses it directly.

**Deriving a key.** `derive_key(root: str, purpose: bytes) -> bytes` returns 32 bytes from HKDF-SHA256 over the root key string, encoded as UTF-8 exactly as configured. The salt is `b"langflow/root-key/hkdf-salt/v1"` and the info is the purpose label.

| Operation | Purpose label | Root | The derived key is |
|---|---|---|---|
| Encrypt stored credentials | `b"langflow/credential-encryption/aes-256-gcm/v1"` | The secret key | The AES-256-GCM key |
| Sign maintenance-task headers | `b"langflow/maintenance-task-signing/hmac-sha256/v1"` | The secret key | The HMAC-SHA256 key in `maintenance._signature` |
| Sign HS256 tokens | `b"langflow/token-signing/hs256/v1"` | The token-signing key when it is set, and the secret key otherwise | The HMAC-SHA256 key PyJWT signs and verifies with |

Two operations already have their own key and don't change:

- The SSO client secret is encrypted under a key derived from the secret key with its own salt and info, in `sso_secret.py`. No SSO value needs rewriting.
- RS256 and RS512 tokens are signed with `LANGFLOW_PRIVATE_KEY`, which has one use.

Each fallback key derives its keys the same way. A fallback's derived keys only decrypt and verify.

A key ID still names a root key, never a derived key. The `kid` of an HS256 token is the ID of the root its signing key was derived from.

**The optional token-signing key.** Two new settings in `AuthSettings` give HS256 token signing its own root, so its lifecycle is separate from the encryption key's.

| Setting | Format, default | Meaning |
|---|---|---|
| `LANGFLOW_TOKEN_SIGNING_KEY` | One key; empty | The root for HS256 token signing. When empty, the secret key is the root. |
| `LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS` | Comma-separated keys; empty | Roots that only verify HS256 tokens. |

- Declare both as `SecretStr`, and split the list in the keyring, as for the secret fallbacks. They come from the environment only and are never written to `CONFIG_DIR`. Nothing generates a token-signing key automatically.
- The roots that verify HS256 tokens are, in order: the token-signing key when it is set, or the secret key when it is not; then the token-signing fallbacks; then the secret key fallbacks, but only when the token-signing key is not set.
- So once a token-signing key is set, the secret key and its fallbacks verify no token unless the operator lists them as token-signing fallbacks. That is what makes the two lifecycles separate, and the runbook lists the secret key there for one token lifetime so nobody is signed out.
- Validation at startup, with the secret fallbacks' rules: a fallback equal to the active token-signing root is an error, and empty entries are ignored. A token-signing key shorter than 32 characters logs a warning of its own that names `LANGFLOW_TOKEN_SIGNING_KEY`. A token-signing key that is set but blank, holding only whitespace, is treated as unset, and a warning says that the secret key signs tokens.
- With RS256 or RS512, both settings are ignored with a warning, as `LANGFLOW_PUBLIC_KEY_FALLBACKS` is with HS256.
- `sign-out-all` is unchanged and still ends every session.

**Legacy uses.** A released Langflow version uses the secret key directly. Every process with this change still accepts what such a version produced, in either mode:

- A Fernet value, opened with the secret key or a fallback.
- An HS256 token with no `kid`, verified with each token-verifying root itself, in order. When a token-signing key is set, that key is skipped: no version signs with it directly, so a token with no `kid` verifies only under a token-signing fallback, such as the secret key the runbook lists there.
- A maintenance-task signature made with the secret key or a fallback itself.

These are the only direct uses of a root key that remain. Each one ends by itself: values when `reencrypt` converts them, tokens when they expire, and task signatures when their task runs.

**The mode setting.** Add `SECRET_KEY_MODE` to `AuthSettings`, read from `LANGFLOW_SECRET_KEY_MODE`. Any value other than the two below stops startup, as any invalid setting does.

| Mode | Writes stored credentials as | Signs HS256 tokens with | Signs maintenance headers with |
|---|---|---|---|
| `derived`, the default | `aes-256-gcm` | The derived token-signing key, with a `kid` | The derived key |
| `legacy` | `fernet` | The secret key itself, with no `kid` | The secret key itself |

- `legacy` makes a process write and sign exactly as a released version does, so a released version beside it can read and verify everything it produces. It exists for a rolling upgrade and for the run-up to a downgrade.
- The mode never changes what a process reads or verifies.
- The mode doesn't change the SSO client secret or RS256 and RS512 tokens.
- With HS256, a process refuses to start in `legacy` mode with a token-signing key set. A released version knows nothing of that key, so the two can't be combined. With RS256 or RS512, the token-signing settings are ignored with a warning before this check, so it doesn't apply.
- The startup line that names the key IDs also names the mode and the token-signing key IDs.

### Encryption format

Two formats exist for every stored credential except the SSO client secret, which keeps its own AES-256-GCM envelope unchanged.

| Format name | Cipher | Stored text |
|---|---|---|
| `fernet` | AES-128-CBC with HMAC-SHA256 | A Fernet token. It always starts with `gAAAAA`. |
| `aes-256-gcm` | AES-256-GCM | `lf:v2:<key ID>:<payload>`. The key ID is the 16-character ID of the secret key the value is under. The payload is the unpadded URL-safe base64 of the 12-byte nonce, the ciphertext, and the 16-byte tag, joined in that order. |

**The AES-256-GCM format.**

- The key is the secret key's derived credential-encryption key. See [Key separation](#key-separation).
- The nonce is 12 bytes from `os.urandom`, new for every value.
- The associated data is the text before the payload, `lf:v2:<key ID>`, as bytes. It binds a value to this format and to its key ID, and to nothing else, so a value can still move between rows, as a Fernet token can today.
- A value is shorter than the Fernet token for the same plaintext, so no column needs to grow.
- The pre-1.10.1 legacy key derivation never applies. It exists only to read old Fernet values.
- The root key string is used byte for byte, both to derive the key and to compute the key ID. Under Fernet, a 43-character key and the same key padded with `=` to 44 characters build the same Fernet key, because `ensure_fernet_key` adds the padding. Under `lf:v2:` they are two different keys with two different key IDs, and so is a key with a trailing space or newline. A process given a different string can't open the other's `lf:v2:` values or verify its derived-key signatures. Every process must be given the identical string. The startup log warns about a key with leading or trailing whitespace, and identical strings log identical key IDs.

**Which format is written.** The mode decides, as described under [Key separation](#key-separation): `derived` writes `aes-256-gcm`, and `legacy` writes `fernet`. Reads never depend on the mode.

**Reading.**

- A value that starts with `lf:v2:` names its key. Find the secret key in the keyring with that ID and open the value with that key's derived key. No other key is tried.
- Any other value is opened as a Fernet token under each key in keyring order, as today.
- The error is `cryptography.fernet.InvalidToken` in every failing case, for both formats, so every existing handler keeps working: no key opens a Fernet token, the tag of an `lf:v2:` value does not verify, the value is malformed, or it names a key ID that is not in the keyring.
- When a value names a key ID that is not in the keyring, the log says which ID is missing. An ID is not secret. This tells an operator restoring an old backup which retired key to bring back.

**What the getters return.** `keyring.encryptor` and `keyring.decryptor` return small objects, and each has both of Fernet's two methods: `encrypt(data: bytes) -> bytes` and `decrypt(token: bytes | str) -> bytes`. Either object's `encrypt` writes as the encryptor does, and either object's `decrypt` reads as the decryptor does, with every key in the keyring. They are not `Fernet` instances. Fernet's `ttl` keyword is not accepted, and passing it raises `TypeError`, so no caller can rely on a timestamp check that the `lf:v2:` format can't make. `get_fernet` and `get_fernet_for_decryption` keep their names and delegate, so no call site changes. A fourth caller, `cli/integrity.py`, only checks that the key builds. Put the format's primitives in a module that imports nothing from `langflow`, so both the keyring and `services/secrets/crypto.py` can use it.

**Explicit-key helpers.** In `services/secrets/crypto.py`:

- `encrypt_with_key` takes the format to write. Its default is `aes-256-gcm`.
- `decrypt_with_key` and `decrypt_with_keys` open either format. For an `lf:v2:` value, `decrypt_with_keys` returns the index of the key the value names.
- A new helper reports which format a value is in, and for an `lf:v2:` value, which key ID it names.

`scripts/migrate_secret_key.py` uses `migrate_value`, which reads both formats and writes each value back in the format it had. The script needs no change of its own.

**Recognizing an encrypted value.** Replace every literal `gAAAAA` check with one shared helper that accepts either prefix:

- `AuthService.decrypt_api_key` returns a value that has neither prefix as it is, as it does today for a value without `gAAAAA`.
- `services/variable/service.py` refuses a Generic variable whose value starts with either prefix, and applies its two type-confusion guards to both.
- `mcp_encryption.decrypt_auth_settings`, `cli/integrity.py`, and `rotation._open_path` use the helper.
- `looks_like_fernet_token` gains a counterpart that accepts either format by structure. For `lf:v2:` that means the prefix, a 16-character hexadecimal key ID, valid base64, and at least a nonce and a tag. `migrate_mcp_config` and `_open_path` use it to tell ciphertext from legacy plaintext.

Leave the Alembic migration `d306e5c17c41` alone. It ran against data written before this format existed.

**Background job overrides.** The `fernet-json-v1` label stays on every job, in both formats. It names the envelope, encrypted JSON, and the ciphertext says which cipher it uses. A second label would make online re-encryption rewrite two fields of a row instead of one.

The user-facing docs state the three limits listed under [Security notes](#security-notes): the strength depends on the secret key's randomness, a secret key once used with Fernet gives about 128 bits until it is rotated, and one key is safe for about four billion values.

### Token verification

`verify_jwt` replaces the direct `jwt.decode` calls in `_authenticate_with_token`, `create_refresh_token`, and `revoke_refresh_token`. Callers pass their existing decode options (`require`, `verify_exp`), and their exception handling stays as it is.

1. Build the verification list: the active key first, then the fallbacks. For HS256 these are the roots that verify tokens, in the order [Key separation](#key-separation) gives. For RS256/RS512 they are the derived active public key and the public-key fallbacks.
2. Read the token header without verifying anything (`jwt.get_unverified_header`). A malformed header raises PyJWT's `DecodeError`, as today.
3. If the header has a `kid` that is not a string, raise `jwt.DecodeError`.
4. If the token has a `kid`, verify only with the key that has that ID. For HS256, the ID names a root, and the token is verified with the token-signing key derived from that root, never with the root itself. If no listed key has it, raise `jwt.InvalidSignatureError` and log at DEBUG. This is ordinary traffic: tokens from an external identity provider carry their own `kid` and reach the native check first.
5. If the token has no `kid`, it was issued by a released version or by a process in `legacy` mode. Try each listed key in order. For HS256, try each root itself, never a derived key. When a token-signing key is set, leave it out of this list, because no version signs with it directly. Its fallbacks stay in, so sessions signed with the secret key before the runbook's switch keep working while the secret key is listed there. Move to the next key only on `InvalidSignatureError`. Any other error, such as an expired token, is raised as it is, because the signature already verified. If every key fails, raise `InvalidSignatureError`.
6. Always pass `algorithms=[settings.auth_settings.ALGORITHM]`. Never give an RSA public key to an HMAC algorithm.

A token signed by a fallback key is accepted. Its next refresh returns tokens signed with the active key.

### Auth plugins

The keyring functions are the supported way to sign and verify Langflow's own tokens. An auth service plugin that overrides `create_token` or `_authenticate_with_token`, or verifies through `get_jwt_verification_key`, accepts only the active key, so it signs everyone out at the switch step. A plugin in that position moves to `verify_jwt` and `sign_jwt`.

Key separation adds one more case. `get_jwt_signing_key` and `get_jwt_verification_key` still return the secret key itself for HS256. A plugin that signs with the first issues tokens with no `kid`, which `verify_jwt` accepts as a legacy use, so such a plugin keeps working with a secret key but its tokens don't meet key separation. A plugin that verifies with the second rejects every token a `derived` process signs. Neither function is called by Langflow for signing or verifying any longer, and both get a docstring note saying so.

The case that matters most is a plugin that wraps the built-in service, decodes the token the built-in service just signed, and signs it again with extra claims. In `derived` mode its decode fails, so every sign-in fails. Such a deployment sets `LANGFLOW_SECRET_KEY_MODE=legacy` until its plugin uses `verify_jwt` and `sign_jwt`. In `legacy` mode it behaves exactly as it does on a released version. The same holds for plugin code that recognizes ciphertext by the literal `gAAAA` prefix: it stays in `legacy` mode until it uses the shared helper.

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
  (--expect-fallback-key-id <id> [--expect-fallback-key-id <id> ...] | --no-fallback-keys) \
  --encryption-format aes-256-gcm|fernet \
  [--key-env LANGFLOW_SECRET_KEY] \
  [--fallback-keys-env LANGFLOW_SECRET_KEY_FALLBACKS] \
  [--database-url-env LANGFLOW_MIGRATION_TARGET_URL] \
  [--batch-size 200] \
  [--allow-missing-key-ids]
```

It does two jobs in one run: it moves values off fallback keys, and it converts values to the target format.

- `--expect-active-key-id` is required. The command refuses to run unless the key in `--key-env` has that ID. This guards against running it from an environment still on the stage configuration, which would move every value back under the old key.
- `--expect-fallback-key-id` is required, once for each fallback key. The command refuses to run unless the IDs of the keys in `--fallback-keys-env` are exactly the IDs given, in any order. This guards against running it with a fallback list that differs from the one the processes run with, such as one missing the old key. The refusal names the expected and the actual IDs. IDs are not secret.
- A rotation needs at least one fallback key to identify values still encrypted with it.
- `--no-fallback-keys` lifts that refusal, for a run that only converts the format when no rotation is in progress. It can't be combined with `--expect-fallback-key-id`. With it, the command refuses to run if the variable that `--fallback-keys-env` names lists any key.
- `--encryption-format` is required and is the target format. It has no default and never follows the environment, for the reason the key-ID options exist: a run from the wrong shell must not convert the database. The report names the target format.
- These checks run in this order, before the command reads or writes the database: the active key ID, then the presence and validity of the fallback keys, then the fallback key IDs, then the participants.
- Before its first write, the command reads every location once and refuses to run, exit 1, when any `lf:v2:` value names a key ID that is not in the shell's keyring. No row is written. The message names the missing key IDs, never a key or a value, and gives the two likely causes: the shell's key string is not identical to the processes', or the values need a retired key, listed as a fallback. This closes the case where the old key changes shape on its way into the fallback list, and the case where a shell's string differs, whenever at least one `lf:v2:` value exists.
- `--allow-missing-key-ids` lifts that refusal, for a restored backup whose retired key is gone. Such values are then left alone and reported in `missing_key_ids`, as before. Like `--encryption-format`, it is never read from the environment.
- Key material comes only from named environment variables, as in the existing `secrets` commands.

Running it before every process has the switch configuration is harmless for the key. After the stage step, every process can read values under the new key. It just leaves the job unfinished, and the audit before retirement catches that.

The format is different. Converting to `aes-256-gcm` while any process still runs a released version is not harmless: that process reads each converted value as plaintext. The command can't see which versions are running, so the required option and the runbook order are the guard. Convert only after every process runs a version with this change.

What it does:

1. Load participants. Refuse to run if any installed participant does not declare `supports_online_reencrypt = True`. Add that attribute to the `RotationParticipant` protocol and read it with `getattr(..., False)`, so existing participants are refused until they opt in. The offline `preflight` and `prepare` hooks are not called. Old values stay readable throughout, so there is no external state to invalidate.
2. Walk every location in the inventory the offline command uses (`LOCATIONS` plus participant locations). Reuse the existing selectors and JSON-path handling.
3. Process each table in batches ordered by primary key. Read each batch outside any write transaction, and write each changed row in its own short transaction. Read each row's primary key and its value as text (`CAST(column AS TEXT)` for JSON and JSONB columns). For each value, find which key opens it:
   - Active key, in the target format: leave it. An SSO client secret has one format, so only its key matters.
   - A fallback, or the active key in the other format: encrypt it with the active key in the target format, then write it with `UPDATE ... WHERE pk = :id AND CAST(column AS TEXT) = :as_read`. If no row matches, an app process changed it in the meantime. Count a miss and move on.
   - No key: leave it, and record a finding with the table, column, and row ID only, as the audit does today.
4. Repeat whole passes until a pass changes nothing and misses nothing, up to three passes. Another pass is also needed when an app process reads a JSON value, changes one field, and writes the whole value back with another field still under the old key.
5. Run the audit and print its report. Exit 1 if any value cannot be read, needs a fallback key, or uses the wrong format. Otherwise exit 0.

No locks are held across rows, and an app write is never overwritten. Running two copies at once is safe: one copy's update simply misses where the other already wrote. A run that fails partway keeps every row it already wrote, and running it again is safe; its error message says so.

The command never prints key material or values, and it sanitizes driver and plugin errors the way the offline command does. It writes no `secret_rotation` receipt. Nothing reads receipts, and an online run can't promise what an offline receipt promises, because writers keep running afterward.

### Audit by key

Extend `langflow secrets audit`:

- New option `--fallback-keys-env`, default `LANGFLOW_SECRET_KEY_FALLBACKS`. Without `--require-active`, when the variable is unset or empty, the audit keeps today's exit codes and output fields. With `--require-active`, it refuses to run, as described below.
- The report adds `active_key_id`; `by_key`, a map from key ID to the number of values that key opens; and `under_fallback`, the total opened by fallback keys.
- `--require-active` also fails the audit if any value requires a fallback key. It requires at least one configured fallback key.
- `--require-active` requires `--expect-active-key-id` and `--expect-fallback-key-id`, with the same refusals as `reencrypt`. Without either option, the command exits with a usage error (exit code 2).
- Without `--require-active`, both options are optional. When given, they are still checked, with the same refusals.
- Without `--require-active`, any unreadable value still makes it exit 1, as today.
- The report always adds `by_format`, a map from format name to a count of readable values. Its possible keys are `aes-256-gcm`, `fernet`, and `sso-aes-256-gcm` for the SSO client secret's envelope. A format with no readable values is left out of the map.
- The report always adds `missing_key_ids`, a map from key ID to the number of `lf:v2:` values that name a key not in the keyring. Those values also count as unreadable. The map tells an operator which retired key a restored backup needs.
- A value with no ciphertext prefix, in a location that never supported plaintext, fails with the reason `not_encrypted` instead of `unreadable_secret`. No key can fix it. A **Generic** variable changed to **Credential** without a new value used to leave one. That change now encrypts the stored value.
- New option `--require-format <format>` adds an exit rule: exit 1 when any value is in the other of `aes-256-gcm` and `fernet`. SSO values never count against it. `--require-format aes-256-gcm` is the evidence that no stored value is in the 128-bit format. It combines with `--require-active`, and then both rules must pass.

`services/secrets/crypto.py` gets `decrypt_with_keys(encrypted, keys) -> tuple[str, int]`, returning the plaintext and the index of the key that opened it, plus an SSO equivalent. `_scan` uses them.

### Other places that read the secret key

- `langflow secrets rotate`, the offline command: reads both formats. It takes an optional `--encryption-format`. Without it, each value keeps the format it had, so an existing script neither converts a database by accident nor hands a participant a format it can't read. Nothing else about it changes.
- `cli/integrity.py` (credentials check): count values a fallback opens as readable, and report how many there are in the check's problems. The summary stays the same, because instance migration compares it before and after the values are re-encrypted.
- `cli/migration_preflight.py`: `_settings_with_key` builds the target's settings with no fallback keys, so the target-key check tries only the key the target will receive.
- Instance migration checks every secret location before copying the database. Unreadable values and values under fallback keys both stop the copy. An instance that is already on PostgreSQL has no database copy, so the check of the copied data asks the same question. Configured but unused fallback keys are allowed.
- Instance migration, the new instance's settings (`start_settings` in `api/utils/migration_target.py`): when this instance has a token-signing key, list `LANGFLOW_TOKEN_SIGNING_KEY` as a value the admin fills in, as `LANGFLOW_SECRET_KEY` is. Without it, every session ends at cutover. When this instance runs in `legacy` mode, list `LANGFLOW_SECRET_KEY_MODE=legacy`. Token-signing fallbacks are not carried, so a session still under one signs in again.
- Instance migration, the scrubbed environments (`migration_target.py` and `migration_copies.py`): keep `LANGFLOW_SECRET_KEY_MODE` beside `LANGFLOW_SECRET_KEY`, so a command that writes a value writes the format this instance writes. The copy commands also keep `LANGFLOW_SECRET_KEY_FALLBACKS`, because a knowledge base copy reads credentials that can still be under a fallback key. Those commands verify no token, so they get no token-signing key.

### Rotation runbooks

Each step is one configuration change applied to every API, worker, and listener process through a rolling restart, except the commands.

**Preconditions for every runbook:**

- Every process gets its keys from its environment (or the same settings source), so no process depends on a `CONFIG_DIR/secret_key` or `private_key.pem` file another process wrote.
- Every process runs a Langflow version with fallback support. Don't downgrade during a rotation.

**Key IDs.** The commands below name keys by ID (`<new id>`, `<old id>`, `<id>`). Read the IDs from the processes' startup INFO lines, which name each process's active key ID and fallback key IDs, not from `langflow secrets key-id` in the operator's shell. The `--expect-*` options then refuse to run when the shell's key string differs from the processes'. Without that guard, the runbooks can fail quietly. For example, a process that reads its key from a file keeps a trailing newline that `$(...)` strips in the shell. A released version may never have shown the difference, because Fernet tolerates some differences like it, but under `lf:v2:` the two strings are two keys. While the database holds no `lf:v2:` value, a `reencrypt` run from that shell opens every Fernet value, rewrites it under the shell's key ID, and exits 0, and no process can open the result. Once any `lf:v2:` value exists, the run refuses instead, because that value names a key ID the shell lacks. `langflow secrets key-id` stays the way to compute a new key's ID before deploying it, and to read the ID a process holds when that process logs no startup line: run it in the process's environment.

**Scheduled rotation of `LANGFLOW_SECRET_KEY`:**

1. **Stage.** Generate the new key. Set `LANGFLOW_SECRET_KEY_FALLBACKS=<new>` and keep `LANGFLOW_SECRET_KEY=<old>`. After this rollout, every process can read values and verify tokens made with the new key, though nothing makes them yet. Check that every process's startup line shows the same active key ID and fallback key ID.
2. **Switch.** Set `LANGFLOW_SECRET_KEY=<new>` and `LANGFLOW_SECRET_KEY_FALLBACKS=<old>`. During this rollout, processes on either configuration read what the other writes and accept the other's tokens. After it, every process's startup line shows `<new id>` as its active key ID and `<old id>` as its fallback key ID.
3. **Re-encrypt.** After the switch rollout finishes, run `langflow secrets reencrypt --expect-active-key-id <new id> --expect-fallback-key-id <old id> --encryption-format aes-256-gcm`, or `--encryption-format fernet` while the processes run in `legacy` mode.
4. **Retire.** After the last process switches, wait out the longer of the access-token and refresh-token lifetimes (`LANGFLOW_ACCESS_TOKEN_EXPIRE_SECONDS`, 1 hour by default, and `LANGFLOW_REFRESH_TOKEN_EXPIRE_SECONDS`, 7 days by default), using the longest value any process has used. Then every old-key token has expired and active sessions have refreshed onto the new key. Right before the change, run `langflow secrets audit --require-active --expect-active-key-id <new id> --expect-fallback-key-id <old id>`. If it passes, remove `LANGFLOW_SECRET_KEY_FALLBACKS`. After the rollout, run the same command once more, with both keys still in the shell, to catch an old value written back late. A plain `langflow secrets audit` isn't enough here: with the old key still in `LANGFLOW_SECRET_KEY_FALLBACKS` in the shell, it counts such a value as readable and exits 0.
5. **Keep the old key until the last audit passes.** Keep the retired key on hand, stored as carefully as before, until that audit after the rollout passes. A value written back late under the old key opens only with that key.

The audit gate covers stored values only. The token wait is a timer the operator keeps from the switch. The wait applies only when the secret key signs tokens. With a token-signing key set, or with RS256 or RS512, skip the wait and retire as soon as the audit passes, unless a maintenance task queued before the switch rollout finished is still waiting. `verified_task_caller` checks a maintenance task's signature against every secret key, fallbacks included. Once the old key is gone, a task signed with it has no verified caller, so while maintenance mode is on, the worker requeues it without running it until maintenance mode ends.

**Weekly rotation.** With HS256 and no token-signing key, the wait in step 4 is seven days by default, so a weekly rotation would start before the last one retires its key. Give token signing its own key first, as described below, or use RS256.

**Backups.** A database backup taken before a re-encryption still needs the key that was active then. Keep each retired key, stored as carefully as before, for as long as such a backup may be restored. After a restore, `langflow secrets audit` lists the key IDs that are missing.

Step 1 lets a process still on the old configuration read what an updated process writes during step 2. Skipping it causes errors for the length of the step 2 rollout. It also makes rolling back step 2 safe.

**Scheduled rotation of `LANGFLOW_PRIVATE_KEY` (RS256/RS512):** the same steps with `LANGFLOW_PUBLIC_KEY_FALLBACKS` in place of the secret fallbacks: stage the new public key, switch to the new private key with the old public key as a fallback, skip step 3, and remove the fallback after the same wait as step 4. Give any outside service that verifies Langflow tokens the new public key at the stage step, and remove the old one at retirement. This can run alongside a secret-key rotation.

**Leak response for `LANGFLOW_SECRET_KEY`:**

1. **Sign everyone out.** Run `langflow secrets sign-out-all`. Every session ends at once, and a token forged without the user's new `session_version` fails.
2. **Stage** as above.
3. **Switch** as above.
4. **Re-encrypt** as above.
5. **Retire** as soon as `langflow secrets audit --require-active --expect-active-key-id <new id> --expect-fallback-key-id <old id>` passes. There is no waiting period, even if a maintenance task signed with the old key then waits for maintenance mode to end. After the rollout, run the same command once more, as above.
6. **Keep the old key until the last audit passes**, as above.
7. **Revoke what Langflow issued, if the database or a backup may also be exposed.** Anyone with the old key and such a copy can decrypt every user's Langflow API keys (`apikey.api_key`), trigger signing secrets, and MCP project API keys (`folder.auth_settings`), and those keep working after rotation. Revoke and reissue them with the existing per-key tools.
8. **Rotate provider credentials** stored in Langflow, at each provider, for the same reason.

**Leak response for `LANGFLOW_PRIVATE_KEY`:** sign everyone out, stage the new public key, then switch to the new private key without listing the old public key as a fallback. Update outside verifiers at the switch.

### Upgrade and key-separation runbooks

**Upgrading to the first version with AES-256 and key separation.**

`<id>` below is the active key ID in the startup lines of the processes on the new version, never one computed in the shell.

When there is one process, and it stops before the process on the new version starts, upgrade and start. Set nothing. Stored values open as before, and existing sessions continue. Then run steps 4 to 6. A single-replica deployment that rolls, so the old and the new process overlap, is not one process here: it uses the hold step. When every process stops together, the same applies, but check right after the start that every process's startup line shows the same active key ID, and fix any difference before steps 4 to 6. To check before any process writes `lf:v2:`, start every process with `LANGFLOW_SECRET_KEY_MODE=legacy`, do the check at the end of step 2, and continue from step 3.

For a rolling upgrade:

1. **Hold.** Set `LANGFLOW_SECRET_KEY_MODE=legacy` in every process's environment. A released version ignores it.
2. **Upgrade.** Roll out the new version. Every upgraded process still writes and signs as a released version does, so the processes not yet upgraded can read and verify everything. Then check that every process's startup line shows `mode legacy` and the same active key ID. A difference means a process has a different key string. Fernet may have tolerated it, but `lf:v2:` won't, and step 3 is where it starts to matter. Give every process the identical string, roll, and check again before step 3.
3. **Release.** After every process runs the new version, remove the setting and roll again. During this rollout, a process in either mode reads and verifies what the other produces.
4. **Convert.** Run `langflow secrets reencrypt --expect-active-key-id <id> --no-fallback-keys --encryption-format aes-256-gcm`. If a key rotation is in progress, name its fallback IDs instead of passing `--no-fallback-keys`. The command refuses to run when the shell's key doesn't have the ID `<id>`.
5. **Prove.** Run `langflow secrets audit --require-format aes-256-gcm`. It exits 0 when no stored value remains in the 128-bit format. If it exits 1 and `missing_key_ids` lists `<id>`, the shell holds a different key string from the processes. Fix the shell's string and run steps 4 and 5 again.
6. **Rotate.** The secret key was used with Fernet, so values under it have about 128 bits of strength even after step 4 (see [Security notes](#security-notes)). For 256-bit strength end to end, run the scheduled rotation of `LANGFLOW_SECRET_KEY` under [Rotation runbooks](#rotation-runbooks) to a new key.

Tokens signed before step 3 keep verifying until they expire or refresh, so nobody signs in again.

Skipping the hold step is not safe with more than one process. A process still on a released version reads an AES-256 value as plaintext and sends its ciphertext to the provider as the credential, and it rejects every token an upgraded process signs.

**Giving HS256 token signing its own key.** Do this after the upgrade, with every process in `derived` mode.

1. **Stage.** Generate the token-signing key. Set `LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS=<signing key>`. Every process can now verify tokens signed with it, though nothing signs with it yet.
2. **Switch.** Set `LANGFLOW_TOKEN_SIGNING_KEY=<signing key>` and `LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS=<secret key>`. If a secret-key rotation is not yet retired, list its old secret key there too. After the rollout, check that every process's startup line shows the same token-signing active key ID.
3. **Retire.** Wait out the longer of the token lifetimes, as in a scheduled rotation. Then remove the secret keys from `LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS`. From here on, the secret key verifies no token.

Rotating the token-signing key later takes the same three steps with a new key, and no re-encryption.

**Before a downgrade to a released version.**

1. If a token-signing key is set, remove it by running its runbook in reverse, or accept that every session ends.
2. Set `LANGFLOW_SECRET_KEY_MODE=legacy` on every process and roll. Then check that every process's startup line shows `mode legacy` and the same active key ID. That ID is `<id>` below. Take it from those lines, not from the shell.
3. Run `langflow secrets reencrypt --expect-active-key-id <id> --no-fallback-keys --encryption-format fernet`. It refuses to run when the shell's key doesn't have the ID `<id>`.
4. Run `langflow secrets audit --require-format fernet`. Continue only when it exits 0. If `missing_key_ids` lists `<id>`, the shell holds a different key string from the processes. Fix it and repeat steps 3 and 4.
5. Stop every process, and run the same audit once more. A request that read a value before step 3 can write it back afterward, and a released version would read that value as plaintext with nothing left to report it. If the audit fails, start the processes, repeat steps 3 and 4, and stop them again.
6. Start the released version.

When the downgrade is itself a rolling restart, replace steps 5 and 6: wait out the longest request, run the audit again right before the first process changes version, and accept that the window is small but not closed.

A session that has not refreshed since step 2 signs in again after the downgrade. To avoid that, wait out the refresh-token lifetime between steps 2 and 4.

Queued maintenance tasks need the same care. A task queued by a superuser's request while maintenance mode is on carries a signature, and a released version accepts only one made with the secret key itself. A worker on a released version therefore rejects the signature on a task that a process in `derived` mode queued, and `MaintenanceTask.__call__` treats that task as having no verified caller. While maintenance mode is on, `write_refusal` refuses such a task, and the worker requeues the delivery without running it, again on each delivery, until maintenance mode ends. Then the task runs. Before starting the released version, let every task queued before the step 2 rollout finished run, or accept that those tasks wait for maintenance mode to end.

### Scope of this design

Tracked in LE-3649. Several architectures for key management are possible, and none is selected. This design builds the first of them, a keyring that Langflow manages. The table names each capability and where this design stands on it.

| Capability | This design |
|---|---|
| Operation with no cloud KMS, including air-gapped installs | Met. Keys come from the environment, and nothing calls out. |
| A versioned AES-GCM format | Met. `lf:v2:<key ID>:<payload>` with AES-256-GCM. |
| Reading and migrating existing Fernet data | Met. Fernet stays readable, and `reencrypt` converts it. |
| Re-encryption that is safe with replicas, concurrent writes, rolling restarts, and interruption | Met by `reencrypt`. |
| A background sweep, not only conversion on read | Met by `reencrypt`. |
| Preserving unreadable records | Met. `reencrypt` leaves them alone and reports them. |
| Refusing an unsafe key retirement | Met by `audit --require-active`. |
| One key for each purpose | Met by derived keys. |
| Separate lifecycles for the encryption key and the token-signing key | Met with the token-signing key, or with RS256 or RS512. |
| No key material in logs or output | Met. Keys are named by ID only. |
| The right historical key for a restored backup | Met in part. `audit` names the missing key IDs. Keeping retired keys is the operator's job. |
| Evidence of rotation that exposes no secret | Met in part. `audit` reports values by key and by format. Nothing records when a key became active. |
| Scheduled, automated rotation with alerts | Not built. Every step is one configuration change or one command with an exit code, so an operator or a script can run it. Nothing in Langflow schedules a rotation, generates a key, or knows a key's age. |
| A rotation coordinator with a lease | Not built. Two `reencrypt` runs at once are safe, and the key-ID checks refuse a run from the wrong configuration. |
| An encryption-provider interface, envelope encryption with an on-premises KMS, or a local encryption service | Not built. The keyring is the one place a provider would plug in. |
| Validation on Kubernetes and OpenShift, including disconnected operation and backup recovery | Outside this pull request. |

### What stays the same

- Values already stored. They stay readable as they are, and only `reencrypt` and `rotate` convert them.
- The offline `langflow secrets audit` (without fallbacks) and `langflow secrets rotate`, the `secret_rotation` table, and the legacy `scripts/migrate_secret_key.py`, apart from reading both formats, the optional `--encryption-format`, and the audit's two new report fields.
- The SSO client secret's envelope, and RS256 and RS512 token signing.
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
- Derived keys separate operations, not secrets. Anyone who learns the secret key can derive every key that comes from it, so a leaked secret key is still a full leak. Separation means a weakness in one operation can't expose the key of another. An install that wants a leaked encryption key to forge no token sets a token-signing key or uses RS256.
- A token-signing key is as sensitive as the secret key. Store and pass it the same way.
- The legacy uses add no exposure. Whoever could forge a token with the secret key itself could also derive the token-signing key from it, unless a token-signing key is set, and then the secret key verifies no token.
- A process on a released version must never run beside a process in `derived` mode. The hold step of the upgrade runbook is the guard.
- An AES-256-GCM value has 256 bits of strength only when the secret key has that much randomness. A generated key does. A short hand-typed key does not, in either format, and startup already warns about one.
- A secret key that was ever used with Fernet, by a released version or in `legacy` mode, was used there as two 128-bit halves. Values under that key have about 128 bits of strength even after conversion to AES-256-GCM. Rotating to a new secret key that has only ever been used in `derived` mode removes the limit.
- A random 96-bit nonce is safe for about four billion values under one key. No install approaches that, and each rotation starts the count again.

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

For AES-256 and key separation, the builder should also cover at least:

- Key derivation: each purpose label gives a different key from the same root; the same root and label always give the same key; known-answer vectors pin the salt and the labels so a later edit can't change them unnoticed.
- The AES-256-GCM format: a round trip; the stored text matches `lf:v2:<16 hex>:<base64url>`; two encryptions of one plaintext differ; a changed tag, nonce, ciphertext, or key ID fails; a truncated or non-base64 value fails; every failure raises `InvalidToken`.
- Reading: a `derived` process and a `legacy` process each open what the other wrote; a value that names a fallback's ID opens; a value that names an unknown ID fails, and the log names the ID and no key.
- The mode: `derived` writes `lf:v2:` and `legacy` writes a Fernet token, through `encrypt_api_key`, the MCP helpers, the variable service, and the background job overrides; an invalid mode stops startup; `legacy` with a token-signing key stops startup; the startup line names the mode.
- Every place that recognizes ciphertext treats an `lf:v2:` value as a `gAAAAA` value is treated today: `decrypt_api_key`, `decrypt_auth_settings`, `is_encrypted`, the three Generic-variable guards, the integrity check, and `_open_path` with and without `allow_plaintext`.
- Tokens: a `derived` process signs HS256 with the derived key and a `kid`; that token doesn't verify with the secret key itself; a `legacy` process signs with the secret key and no `kid`; each mode verifies the other's tokens; a token with no `kid` never verifies against a derived key; RS256 behavior is unchanged in both modes.
- The token-signing key: when it is set, tokens are signed with its derived key; the secret key and its fallbacks verify nothing unless listed as token-signing fallbacks; each step of its runbook keeps every earlier token valid; its validation rules; it is ignored with a warning under RS256.
- Maintenance headers: signed with the derived key in `derived` mode and with the secret key in `legacy` mode; each mode verifies the other's; a fallback's derived key verifies.
- `secrets reencrypt`: a Fernet value under the active key converts to AES-256; `--encryption-format fernet` converts back; a value under a fallback moves key and format in one write; `--no-fallback-keys` runs with no fallbacks, can't be combined with `--expect-fallback-key-id`, and refuses when the variable lists a key; the command refuses to run without `--encryption-format`, whatever `LANGFLOW_SECRET_KEY_MODE` says; the exit code counts off-format values; an SSO value is never rewritten for format.
- `secrets audit`: `by_format` and `missing_key_ids` are always present; `--require-format` exit codes for each format, alone and with `--require-active`; an SSO value never counts against it.
- `secrets rotate` and `scripts/migrate_secret_key.py` read both formats and keep each value's format; `rotate --encryption-format` converts.
- A rolling-upgrade test in the style of the rolling-rotation test: a stand-in for a released version, which uses the secret key directly and treats a value without `gAAAAA` as plaintext, shares a database with a `legacy` process and reads everything it writes and verifies every token it signs. The same holds for each step of the upgrade and downgrade runbooks.

## Left to the builder

- Default batch size and the pass limit.
- Exact log and error wording, within the rules above.
- Whether to cache built `Fernet` and `MultiFernet` objects. Building them per call matches today's behavior.
- Where in startup the keyring is first built and logged.
- Whether `sign-out-all` also deletes rows in the refresh-session table. The `session_version` check already blocks them.
- The names of the new module and helpers, and whether to cache derived keys. Deriving one takes microseconds.
- Whether `SecretLocation.codec` keeps the name `"fernet"` for locations that now hold either format. Keeping it means existing participants need no change.

## Follow-ups

- The Kubernetes operator runs the runbooks, using rollout status between steps and `secrets audit --require-active` as the data gate.
- Check whether the enterprise auth service signs or verifies tokens outside the keyring, and route it through `sign_jwt` and `verify_jwt` if so.
- Enterprise participants declare `supports_online_reencrypt` once they are confirmed safe online.
- A bulk command to revoke and reissue Langflow-issued secrets after a leak.
- A JWKS endpoint publishing active and fallback public keys, coordinated with the enterprise signer's endpoint.
- User-facing docs for the new settings, commands, and runbooks, for the docs writer to review. The auth page also links to a `SECURITY.md` section on rotation that no longer exists.
- Switching `LANGFLOW_ALGORITHM` without signing everyone out.
- Not in this design: rotation on a schedule, a record of when each key became active, status and overdue alerts, a coordinator with a lease, and an encryption-provider interface for an on-premises KMS or a local encryption service.
- A mode that refuses every legacy use, and then removing Fernet.
- Move the enterprise auth plugin to `verify_jwt` and `sign_jwt`, and its ciphertext check to the shared helper. Until then, an enterprise install runs in `legacy` mode. See [Auth plugins](#auth-plugins).
