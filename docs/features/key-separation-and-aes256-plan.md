# AES-256 and Key Separation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Encrypt stored credentials with AES-256-GCM, give each use of `LANGFLOW_SECRET_KEY` its own derived key, and let an operator roll the change out and back with rolling restarts only.

**Architecture:** A new leaf module, `services/secrets/formats.py`, holds key derivation, the `lf:v2:` format, and ciphertext recognition. The keyring uses it to write the format the mode selects, to read both formats, and to sign HS256 tokens and maintenance headers with derived keys. The offline and online secrets commands learn the second format through the explicit-key helpers in `services/secrets/crypto.py`.

**Tech Stack:** Python 3.11–3.14, `cryptography` (AES-GCM, HKDF, Fernet), PyJWT, SQLAlchemy Core, pydantic-settings, Typer, pytest.

**Spec:** `docs/features/zero-downtime-key-rotation.md`. Read "Key separation", "Encryption format", "Token verification", "Re-encrypting while Langflow serves", "Audit by key", "Other places that read the secret key", and "Upgrade and key-separation runbooks" first. This plan argues from them.

**Starting point:** the rotation work in that spec is already on this branch (`feat/zero-downtime-key-rotation`): the keyring, fallback keys, `reencrypt`, `audit --require-active`, and `sign-out-all`. Nothing in this plan exists yet.

## Global Constraints

- Derivation: `HKDF(algorithm=SHA256, length=32, salt=b"langflow/root-key/hkdf-salt/v1", info=<purpose>)` over `root.encode()`, the root string exactly as configured, never stripped.
- Purpose labels: `b"langflow/credential-encryption/aes-256-gcm/v1"`, `b"langflow/maintenance-task-signing/hmac-sha256/v1"`, `b"langflow/token-signing/hs256/v1"`.
- Stored format: `lf:v2:<key ID>:<payload>`. Key ID is `keyring.secret_key_id(root)`, 16 lowercase hexadecimal characters. Payload is unpadded URL-safe base64 of `nonce(12) || ciphertext || tag(16)`. Nonce is `os.urandom(12)`. Associated data is `f"lf:v2:{key_id}".encode()`.
- Every decryption failure of either format raises `cryptography.fernet.InvalidToken`. An `lf:v2:` value is opened only with the root its key ID names. The pre-1.10.1 short-key derivation never applies to it.
- Settings, all in `AuthSettings`: `SECRET_KEY_MODE: Literal["derived", "legacy"] = "derived"`, `TOKEN_SIGNING_KEY: SecretStr = ""`, `TOKEN_SIGNING_KEY_FALLBACKS: SecretStr = ""`. The two keys come from the environment only and are never written to `CONFIG_DIR`.
- The mode changes only what a process writes and signs, never what it reads or verifies.
- No new code passes `LANGFLOW_SECRET_KEY` or a fallback to a cipher, HMAC, or PyJWT directly. The only direct uses are the legacy uses the spec lists.
- A fallback root never encrypts or signs.
- The SSO envelope, RS256 and RS512 signing, key IDs, `receipt_fingerprint`, `key_fingerprint`, the job label `fernet-json-v1`, and Alembic `d306e5c17c41` do not change.
- `get_fernet`, `get_fernet_for_decryption`, `get_jwt_signing_key`, `get_jwt_verification_key`, `looks_like_fernet_token`, and every name in `scripts/migrate_secret_key.py`'s `__all__` keep their names and import paths.
- Secrets commands read key material only from named environment variables, print JSON, never print keys or values, and sanitize driver and plugin errors as `cli/secrets.py` does today.
- Run Python through `uv run`. Backend tests: `LANGFLOW_CONFIG_DIR=$(mktemp -d) uv run pytest <path> -v`. lfx tests: `cd src/lfx && uv sync --dev && uv run pytest <path> -v`.
- `make lint` must pass with no new `ty-baseline.json` entries. Commit with `uv run git commit` and Conventional Commit messages. No AI attribution or co-author trailers.
- Known-answer values for root `langflow-test-root-key-0123456789abcdef`:
  - key ID `83027ee63a9150f8`
  - credential encryption `7c65f85d30da90ed44d919c3fc54a08ba0b736e15ab0d4f127ed23ce7782ccc7`
  - maintenance signing `ecc471f16a844bc53c5aeeefe5055e2931a1478d6bf4725f11f952391ad9688a`
  - token signing `b2784db71fa493d1fb6308e8061578a8a7d1ae6412a82a663206c2fc8d43038b`

## Review Focus

1. **A root key with a trailing newline or surrounding whitespace** (common when a Kubernetes secret is made from a file): the same string gives the same derived keys and the same key ID in a stored value whether it is active or a fallback. Test in Task 2.
2. **A root key shorter than 32 characters:** it writes and reads `lf:v2:` values, it still reads its Fernet values including pre-1.10.1 ones, and an `lf:v2:` value under a short fallback opens. Test in Task 3.
3. **A value passed to the decryptor as `str`, as `bytes`, or as bytes that are not UTF-8:** each opens or raises `InvalidToken`, never `UnicodeDecodeError` or `binascii.Error`. `decrypt_api_key` retries with a `str`. Test in Task 3.
4. **An empty plaintext:** it encrypts to a value whose payload is exactly 28 bytes, and every recognizer accepts that value as ciphertext. Test in Task 2.
5. **A stored value that starts with `lf:v2:` but is not a well-formed value** (cut off, wrong-length or uppercase key ID, bad base64): `decrypt_api_key` returns `""` as it does for a damaged Fernet token, the offline scan reports the row as unreadable and never as plaintext, and `reencrypt` leaves it untouched. Tests in Tasks 3 and 7.

---

### Task 1: Settings

**Files:**
- Modify: `src/lfx/src/lfx/services/settings/auth.py`
- Test: `src/lfx/tests/unit/services/settings/test_key_fallback_settings.py`

**Interfaces:**
- Produces: `AuthSettings.SECRET_KEY_MODE: Literal["derived", "legacy"]`, `AuthSettings.TOKEN_SIGNING_KEY: SecretStr`, `AuthSettings.TOKEN_SIGNING_KEY_FALLBACKS: SecretStr`.

- [ ] **Step 1: Write the failing tests** in the existing file, following its fixtures:

```python
def test_secret_key_mode_defaults_to_derived(auth_settings): assert auth_settings.SECRET_KEY_MODE == "derived"
def test_secret_key_mode_reads_legacy_from_env(monkeypatch, ...): # LANGFLOW_SECRET_KEY_MODE=legacy -> "legacy"
def test_secret_key_mode_rejects_other_values(monkeypatch, ...): # "fernet" -> pydantic ValidationError
def test_token_signing_settings_default_empty(auth_settings):
    assert auth_settings.TOKEN_SIGNING_KEY.get_secret_value() == ""
    assert auth_settings.TOKEN_SIGNING_KEY_FALLBACKS.get_secret_value() == ""
def test_token_signing_settings_read_from_env(monkeypatch, ...): # both variables round-trip verbatim
def test_token_signing_key_is_not_written_to_config_dir(tmp_path, ...): # no file under CONFIG_DIR holds the value
def test_token_signing_key_repr_hides_value(...): # the value is absent from repr(settings)
```

- [ ] **Step 2: Run them.** `cd src/lfx && uv run pytest tests/unit/services/settings/test_key_fallback_settings.py -v`. Expected: the new tests fail with `AttributeError`.
- [ ] **Step 3: Add the three fields** after `PUBLIC_KEY_FALLBACKS`, declared as `SECRET_KEY_FALLBACKS` is. Descriptions say what each does and that the keys are read from the environment only. Add no validator and no file persistence.
- [ ] **Step 4: Run the tests.** Expected: pass.
- [ ] **Step 5: Commit.** `feat(auth): add secret key mode and token-signing key settings`

### Task 2: The format module

**Files:**
- Create: `src/backend/base/langflow/services/secrets/formats.py`
- Modify: `src/backend/base/langflow/services/secrets/crypto.py` (import the moved names), `src/backend/base/langflow/services/auth/keyring.py` (`secret_key_id` delegates)
- Test: `src/backend/tests/unit/services/secrets/test_formats.py`

**Interfaces:**
- Produces, all in `formats.py`, which imports only the standard library and `cryptography`:

```python
FERNET = "fernet"
AES_256_GCM = "aes-256-gcm"
SSO_AES_256_GCM = "sso-aes-256-gcm"
V2_PREFIX = "lf:v2:"
FERNET_PREFIX = "gAAAAA"
ROOT_KEY_HKDF_SALT = b"langflow/root-key/hkdf-salt/v1"
PURPOSE_CREDENTIAL_ENCRYPTION = b"langflow/credential-encryption/aes-256-gcm/v1"
PURPOSE_MAINTENANCE_SIGNING = b"langflow/maintenance-task-signing/hmac-sha256/v1"
PURPOSE_TOKEN_SIGNING = b"langflow/token-signing/hs256/v1"
FERNET_VERSION_BYTE = 0x80
FERNET_MIN_TOKEN_BYTES = 73

class UnknownKeyIdError(InvalidToken):
    key_id: str  # the ID the value names; not secret

def key_id(root: str) -> str
def derive_key(root: str, purpose: bytes) -> bytes
def encrypt_v2(plaintext: bytes, root: str) -> str
def decrypt_v2(value: str, roots: Sequence[str]) -> tuple[bytes, int]  # plaintext, index of the root named
def v2_key_id(value: object) -> str | None  # the ID a well-formed lf:v2: value names, else None
def looks_like_fernet_token(value: object) -> bool  # moved from crypto.py, same behavior
def value_format(value: object) -> str | None  # AES_256_GCM, FERNET, or None, judged by structure
def looks_like_ciphertext(value: object) -> bool  # value_format(value) is not None
def ciphertext_prefix(value: object) -> str | None  # V2_PREFIX or FERNET_PREFIX when a str starts with one
```

- `key_id` is the body `keyring.secret_key_id` has today, with the context `b"langflow/keyring/key-id/v1"`. `keyring.secret_key_id` keeps its name and calls it.
- `crypto.py` re-exports `looks_like_fernet_token`, `FERNET_VERSION_BYTE`, and `FERNET_MIN_TOKEN_BYTES` from `formats`.
- A well-formed `lf:v2:` value: the prefix, exactly 16 characters from `0-9a-f`, a colon, then base64url with no padding that decodes to at least 28 bytes.
- `decrypt_v2` raises `UnknownKeyIdError` when the value is well formed and no root has the ID it names, and plain `InvalidToken` for a malformed value or a tag that does not verify.

- [ ] **Step 1: Write the failing tests.**

```python
ROOT = "langflow-test-root-key-0123456789abcdef"

def test_key_id_known_answer(): assert key_id(ROOT) == "83027ee63a9150f8"
def test_key_id_matches_keyring(): assert key_id(ROOT) == keyring.secret_key_id(ROOT)
@pytest.mark.parametrize(("purpose", "expected"), [
    (PURPOSE_CREDENTIAL_ENCRYPTION, "7c65f85d30da90ed44d919c3fc54a08ba0b736e15ab0d4f127ed23ce7782ccc7"),
    (PURPOSE_MAINTENANCE_SIGNING, "ecc471f16a844bc53c5aeeefe5055e2931a1478d6bf4725f11f952391ad9688a"),
    (PURPOSE_TOKEN_SIGNING, "b2784db71fa493d1fb6308e8061578a8a7d1ae6412a82a663206c2fc8d43038b"),
])
def test_derive_key_known_answers(purpose, expected): assert derive_key(ROOT, purpose).hex() == expected
def test_derive_key_uses_the_root_verbatim(): assert derive_key(ROOT + "\n", P) != derive_key(ROOT, P)
def test_round_trip(): assert decrypt_v2(encrypt_v2(b"s3cret", ROOT), [ROOT]) == (b"s3cret", 0)
def test_stored_text_shape(): assert re.fullmatch(r"lf:v2:83027ee63a9150f8:[A-Za-z0-9_-]+", encrypt_v2(b"x", ROOT))
def test_two_encryptions_differ(): assert encrypt_v2(b"x", ROOT) != encrypt_v2(b"x", ROOT)
def test_empty_plaintext_has_a_28_byte_payload_and_is_ciphertext(): ...
def test_opens_with_the_named_root_among_several(): assert decrypt_v2(v, ["other", ROOT])[1] == 1
def test_whitespace_root_is_the_same_active_or_fallback(): # value under ROOT+"\n" opens at index 0 and at index 1
def test_unknown_key_id_raises_with_the_id(): # UnknownKeyIdError, .key_id == "83027ee63a9150f8", isinstance InvalidToken
@pytest.mark.parametrize("damage", ["tag", "nonce", "ciphertext", "key_id"])
def test_tampering_raises_invalid_token(damage): ...
@pytest.mark.parametrize("value", ["lf:v2:", "lf:v2:83027ee63a9150f8:", "lf:v2:83027EE63A9150F8:" + P64,
    "lf:v2:83027ee63a9150f:" + P64, "lf:v2:83027ee63a9150f8:not base64!", "lf:v2:83027ee63a9150f8:" + SHORT64])
def test_malformed_values(value):
    assert value_format(value) is None and v2_key_id(value) is None
    assert ciphertext_prefix(value) == "lf:v2:"
    with pytest.raises(InvalidToken): decrypt_v2(value, [ROOT])
def test_value_format(): # v2 -> "aes-256-gcm"; a real Fernet token -> "fernet"; "plain", "", None, 5 -> None
def test_ciphertext_prefix(): # "gAAAAAxyz" -> "gAAAAA"; "lf:v2:x" -> "lf:v2:"; "plain", None, b"gAAAAA" -> None
def test_module_imports_nothing_from_langflow(): # no "langflow" in the module's import statements (ast)
```

- [ ] **Step 2: Run them.** `LANGFLOW_CONFIG_DIR=$(mktemp -d) uv run pytest src/backend/tests/unit/services/secrets/test_formats.py -v`. Expected: collection fails with `ModuleNotFoundError`.
- [ ] **Step 3: Write `formats.py`** with `AESGCM` and `HKDF` from `cryptography`. Turn `InvalidTag`, `binascii.Error`, `ValueError`, and `UnicodeError` into `InvalidToken`.
- [ ] **Step 4: Point `crypto.py` and `keyring.secret_key_id` at it.**
- [ ] **Step 5: Run the new tests and the existing ones that touch the moved names.** `... uv run pytest src/backend/tests/unit/services/secrets src/backend/tests/unit/services/auth/test_keyring.py -v`. Expected: pass.
- [ ] **Step 6: Commit.** `feat(secrets): add key derivation and the AES-256-GCM value format`

### Task 3: Read both formats everywhere

After this task every process reads `lf:v2:` values, and nothing writes them yet.

**Files:**
- Modify: `src/backend/base/langflow/services/auth/keyring.py`, `services/auth/utils.py` (return annotations), `services/auth/service.py` (`_get_decryption_fernet` annotation, `decrypt_api_key`), `services/auth/mcp_encryption.py:82`, `services/variable/service.py:489,653,700,710,804`, `cli/integrity.py:41,295`
- Test: `src/backend/tests/unit/services/auth/test_keyring.py`, `test_decrypt_api_key.py`, `test_mcp_encryption.py`, `src/backend/tests/unit/cli/test_integrity.py`, and the variable service's existing test module

**Interfaces:**
- Consumes: `formats.decrypt_v2`, `formats.ciphertext_prefix`, `formats.UnknownKeyIdError`, `formats.V2_PREFIX`.
- Produces:

```python
class Decryptor:  # keyring.py
    def decrypt(self, token: bytes | str) -> bytes
def decryptor(settings_service: SettingsService) -> Decryptor
```

- `decryptor` still builds the `MultiFernet` when called, so an unusable key raises `ValueError` there as today. `cli/integrity.py:216` relies on that.
- `Decryptor.decrypt`: a token that starts with `lf:v2:` goes to `decrypt_v2` with `secret_keys(settings_service)`; any other token goes to the `MultiFernet`. On `UnknownKeyIdError` it logs at warning level `"Stored value names key ID %s, which is not in the keyring"` and re-raises.
- Every literal `gAAAAA` and `gAAAAAB` check listed under Files becomes a `formats.ciphertext_prefix(...)` call. The three Generic-variable errors name the prefix that matched in place of the literal `'gAAAAA'`.
- `decrypt_api_key` keeps returning `""` when nothing opens a value. Its error log adds the missing key ID when the cause is `UnknownKeyIdError`.

- [ ] **Step 1: Write the failing tests.** `V2 = formats.encrypt_v2(b"sk-123", <active key>)`:

```python
# test_keyring.py
def test_decryptor_opens_a_v2_value_under_the_active_key(...)
def test_decryptor_opens_a_v2_value_under_a_fallback(...)
def test_decryptor_still_opens_fernet_under_active_fallback_and_legacy_short_key(...)
def test_decryptor_accepts_str_and_bytes(...): # same plaintext for V2 and V2.encode()
def test_decryptor_raises_invalid_token_for_non_utf8_bytes(...): # b"\xff\xfe" + b"lf:v2:"
def test_decryptor_unknown_key_id_raises_and_logs_the_id_and_no_key(caplog, ...)
def test_short_root_reads_v2_and_pre_1_10_1_fernet(...): # root "short"; legacy derivation never tried on V2
def test_decryptor_raises_value_error_for_an_unusable_key(...): # unchanged behavior
# test_decrypt_api_key.py
def test_decrypt_api_key_opens_v2(...): assert service.decrypt_api_key(V2) == "sk-123"
def test_decrypt_api_key_returns_empty_for_damaged_v2(...): assert service.decrypt_api_key(V2[:-4]) == ""
def test_decrypt_api_key_returns_empty_and_logs_missing_id(caplog, ...)
def test_decrypt_api_key_still_returns_plaintext_as_is(...): assert service.decrypt_api_key("sk-plain") == "sk-plain"
# test_mcp_encryption.py
def test_is_encrypted_true_for_v2(...); def test_decrypt_auth_settings_opens_v2_fields(...)
def test_encrypt_mcp_config_leaves_v2_values_alone(...)
# variable service tests
def test_generic_variable_cannot_start_with_lf_v2(...): # create and update; message names "lf:v2:"
def test_credential_stored_as_v2_is_treated_as_ciphertext(...): # the paths at lines 489 and 700
# test_integrity.py
def test_credentials_check_counts_a_v2_value_as_readable(...)
def test_credentials_check_reports_a_v2_value_no_key_opens(...)
```

- [ ] **Step 2: Run them.** Expected: the new tests fail; `decrypt_api_key(V2)` returns `V2`.
- [ ] **Step 3: Implement `Decryptor` and `decryptor`.**
- [ ] **Step 4: Replace the prefix checks** in the five files.
- [ ] **Step 5: Run** `... uv run pytest src/backend/tests/unit/services/auth src/backend/tests/unit/cli/test_integrity.py <variable service test module> -v`. Expected: pass.
- [ ] **Step 6: Commit.** `feat(auth): read AES-256-GCM values wherever Fernet values are read`

### Task 4: The mode, and writing AES-256-GCM

**Files:**
- Modify: `src/backend/base/langflow/services/auth/keyring.py`, `services/auth/utils.py` (`get_fernet` annotation), `services/auth/service.py` (`_get_fernet` annotation)
- Test: `src/backend/tests/unit/services/auth/test_keyring.py`, `test_auth_service.py`, `test_mcp_encryption.py`, the background execution test module that covers request overrides

**Interfaces:**
- Consumes: `formats.encrypt_v2`, `AuthSettings.SECRET_KEY_MODE`.
- Produces:

```python
def mode(settings_service: SettingsService) -> str  # "derived" or "legacy"; "derived" when the attribute is absent
class Encryptor:
    def encrypt(self, data: bytes) -> bytes
def encryptor(settings_service: SettingsService) -> Encryptor
```

- `encryptor` still builds `Fernet(ensure_fernet_key(active))` when called, in both modes, so an unusable key raises `ValueError` as today.
- `Encryptor.encrypt` returns `encrypt_v2(data, active).encode()` in `derived` mode and the Fernet token in `legacy` mode.

- [ ] **Step 1: Write the failing tests.**

```python
def test_mode_defaults_to_derived(...); def test_mode_reads_legacy(...)
def test_encryptor_writes_v2_in_derived_mode(...): assert encryptor(s).encrypt(b"x").startswith(b"lf:v2:" + id.encode() + b":")
def test_encryptor_writes_fernet_in_legacy_mode(...): assert formats.value_format(token.decode()) == "fernet"
def test_encryptor_never_uses_a_fallback(...): # the value names the active key's ID
def test_each_mode_reads_what_the_other_wrote(...)
@pytest.mark.parametrize("mode", ["derived", "legacy"])
def test_encrypt_api_key_round_trip(mode, ...): # through AuthService
def test_mcp_helpers_write_the_mode_format(...); def test_variable_service_writes_the_mode_format(...)
def test_background_overrides_round_trip_in_both_modes_and_keep_the_label(...): # label stays "fernet-json-v1"
```

- [ ] **Step 2: Run them.** Expected: fail; values start with `gAAAAA`.
- [ ] **Step 3: Implement `mode`, `Encryptor`, and `encryptor`.**
- [ ] **Step 4: Run the whole unit suite once** to find tests that assumed Fernet output: `LANGFLOW_CONFIG_DIR=$(mktemp -d) uv run pytest src/backend/tests/unit -q -x -n auto`. Fix each by asserting the round trip or by setting `SECRET_KEY_MODE="legacy"` where the test is about Fernet itself. Change no product code for them.
- [ ] **Step 5: Commit.** `feat(auth): write stored credentials as AES-256-GCM by default`

### Task 5: Token signing keys

**Files:**
- Modify: `src/backend/base/langflow/services/auth/keyring.py`, `services/auth/utils.py` (docstrings of `get_jwt_signing_key` and `get_jwt_verification_key` only)
- Test: `src/backend/tests/unit/services/auth/test_keyring_jwt.py`, `test_keyring_startup.py`

**Interfaces:**
- Consumes: `formats.derive_key`, `formats.PURPOSE_TOKEN_SIGNING`, `mode`, the two token-signing settings.
- Produces:

```python
def token_signing_roots(settings_service: SettingsService) -> tuple[str, ...]
```

- Order: the token-signing key when it is set, otherwise the secret key; then the token-signing fallbacks; then the secret key fallbacks, only when the token-signing key is not set. Duplicates are dropped, keeping the first. Fallback lists are split with `parse_secret_fallbacks`.
- `sign_jwt`, HS256, `derived`: sign with `derive_key(roots[0], PURPOSE_TOKEN_SIGNING)` and `kid = secret_key_id(roots[0])`. HS256, `legacy`: sign with the secret key string and no `kid` header. RS256 and RS512: unchanged in both modes.
- `verify_jwt`, HS256: a token with a `kid` is verified only with the derived key of the root that has that ID. A token with no `kid` is tried against each root string in order, never a derived key. The exceptions it raises do not change.
- `validate` adds, for HS256: `KeyringError(setting="LANGFLOW_SECRET_KEY_MODE")` when the mode is `legacy` and a token-signing key is set; `KeyringError(setting="LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS")` naming the 1-based position when a token-signing fallback equals `roots[0]`. With RS256 or RS512, a warning that both settings are ignored, as `_validate_public_key_fallbacks` does for HS256.
- `check_and_log`: the line starts `Secret keyring: mode %s; active key ID %s; fallback key IDs: %s`. For HS256 it ends `; token-signing active key ID %s; token-signing fallback key IDs: %s`. It warns with `SHORT_SECRET_KEY_WARNING` when the token-signing key is shorter than `MINIMUM_SECRET_KEY_LENGTH`, and with the whitespace warning for a token-signing root.

- [ ] **Step 1: Write the failing tests.**

```python
def test_derived_mode_signs_with_the_derived_key_and_a_kid(...):
    token = sign_jwt(s, {"sub": "u"})
    assert jwt.get_unverified_header(token)["kid"] == secret_key_id(KEY)
    jwt.decode(token, derive_key(KEY, PURPOSE_TOKEN_SIGNING), algorithms=["HS256"])
    with pytest.raises(jwt.InvalidSignatureError): jwt.decode(token, KEY, algorithms=["HS256"])
def test_legacy_mode_signs_with_the_secret_key_and_no_kid(...)
def test_each_mode_verifies_the_other(...)
def test_token_without_kid_never_verifies_against_a_derived_key(...): # signed by hand with the derived key, no kid
def test_token_with_kid_signed_by_the_root_itself_is_rejected(...)
def test_token_under_a_secret_fallback_verifies(...): # both the kid form and the no-kid form
def test_token_signing_key_signs_and_names_its_own_id(...)
def test_secret_key_verifies_nothing_once_a_signing_key_is_set(...)
def test_secret_key_listed_as_a_signing_fallback_verifies_both_forms(...)
def test_signing_key_runbook_keeps_every_earlier_token_valid(...): # stage, switch, retire: three settings objects
def test_roots_order_and_dedupe(...)
def test_rs256_is_unchanged_in_both_modes(...); def test_rs256_ignores_signing_settings_with_a_warning(caplog, ...)
# test_keyring_startup.py
def test_legacy_mode_with_a_signing_key_stops_startup(...): # KeyringError, .setting == "LANGFLOW_SECRET_KEY_MODE"
def test_signing_fallback_equal_to_the_active_root_stops_startup(...)
def test_startup_line_names_mode_and_signing_key_ids_and_no_key(caplog, ...)
def test_short_signing_key_warns(caplog, ...)
```

- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Implement.** Replace `_fallbacks` in the HS256 branch of `_verification_keys` with `token_signing_roots`.
- [ ] **Step 4: Update the existing tests in both files** that assert a `kid` token verifies with the secret key itself, or that match the old startup line.
- [ ] **Step 5: Run** `... uv run pytest src/backend/tests/unit/services/auth src/backend/tests/unit/test_cli_preflight.py -v`. Expected: pass.
- [ ] **Step 6: Commit.** `feat(auth): sign HS256 tokens with a derived key and add an optional token-signing key`

### Task 6: Maintenance-task headers

**Files:**
- Modify: `src/backend/base/langflow/services/task/maintenance.py`
- Test: `src/backend/tests/unit/test_maintenance_signature.py`

**Interfaces:**
- Consumes: `formats.derive_key`, `formats.PURPOSE_MAINTENANCE_SIGNING`, `keyring.mode`, `keyring.secret_keys`.
- `_signature(caller, task_id, task_name, secret: str | bytes) -> str`. The payload does not change.

- [ ] **Step 1: Write the failing tests.**

```python
def test_derived_mode_signs_with_the_derived_key(...): # equals _signature(..., derive_key(KEY, PURPOSE_MAINTENANCE_SIGNING))
def test_legacy_mode_signs_with_the_secret_key(...)
def test_each_mode_verifies_the_other(...)
def test_a_fallbacks_derived_and_direct_signatures_verify(...)
def test_token_signing_key_never_verifies_a_task(...)
```

- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Implement.** `maintenance_task_headers` picks the key by mode. `verified_task_caller` accepts either signature for each key in `secret_keys`, each compared with `hmac.compare_digest`.
- [ ] **Step 4: Run the file.** Expected: pass.
- [ ] **Step 5: Commit.** `feat(tasks): sign maintenance-task headers with a derived key`

### Task 7: Offline helpers, the scan, and the audit report

**Files:**
- Modify: `src/backend/base/langflow/services/secrets/crypto.py`, `services/secrets/rotation.py`
- Test: `src/backend/tests/unit/services/secrets/test_rotation.py`, the existing tests of `scripts/migrate_secret_key.py`

**Interfaces:**
- Consumes: everything in `formats`.
- Produces:

```python
# crypto.py
def encrypt_with_key(plaintext: str, key: str, encryption_format: str = AES_256_GCM) -> str
def decrypt_with_key(encrypted: str, key: str) -> str            # either format
def decrypt_with_keys(encrypted: str, keys: Sequence[str]) -> tuple[str, int]  # lf:v2: -> index of the named key
def migrate_value(encrypted: str, old_key: str, new_key: str) -> str | None    # keeps the value's format
# rotation.py
class _Opened(NamedTuple): path; plaintext; key_index; encryption_format: str | None  # None for legacy plaintext
class AuditReport: ...; by_format: dict[str, int]; missing_key_ids: dict[str, int]
def off_format(report: AuditReport, encryption_format: str) -> int  # readable values in the other switchable format
def rewrap(conn, old_key, new_key, *, participants=(), encryption_format: str | None = None) -> AuditReport
def rotate(*, ..., encryption_format: str | None = None) -> AuditReport
```

- `encrypt_with_key` rejects any format other than `AES_256_GCM` and `FERNET` with `ValueError`.
- `decrypt_with_keys` lets `UnknownKeyIdError` through, so the scan can count the ID.
- `_open_path`: a value is ciphertext when `formats.looks_like_ciphertext` says so. For an `allow_plaintext` location, a value is plaintext only when it starts with neither `gAAAA` nor `lf:v2:`.
- `_scan`: `by_format` counts each readable value under `aes-256-gcm`, `fernet`, or `sso-aes-256-gcm`. An `UnknownKeyIdError` adds one to `missing_key_ids[<id>]` and marks the row unreadable. When rewriting, a value is written in `encryption_format`, or in its own format when that is `None`. An SSO value is always written as an SSO envelope.
- `off_format` never counts `sso-aes-256-gcm`.
- `migrate_mcp_config` recognizes values with `formats.looks_like_ciphertext`.
- `_paths` keeps requiring the label `fernet-json-v1`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_encrypt_with_key_defaults_to_v2_and_can_write_fernet(...)
def test_encrypt_with_key_rejects_an_unknown_format(...)
def test_decrypt_with_keys_returns_the_named_keys_index(...): # value under keys[1] -> index 1, keys[0] never tried
def test_migrate_value_keeps_each_format(...): # fernet -> fernet, v2 -> v2, both under the new key
def test_migrate_mcp_config_moves_v2_values_and_leaves_plaintext(...)
def test_audit_reports_by_format(...): # {"aes-256-gcm": 2, "fernet": 1, "sso-aes-256-gcm": 1} for a seeded database
def test_audit_reports_a_missing_key_id_and_counts_the_row_unreadable(...)
def test_audit_treats_a_malformed_v2_value_as_unreadable_not_plaintext(...): # an allow_plaintext column
def test_off_format_ignores_sso(...)
def test_rotate_keeps_each_values_format_by_default(...)
def test_rotate_with_encryption_format_converts(...): # both directions
def test_rotate_never_rewrites_an_sso_value_into_another_format(...)
def test_migrate_secret_key_script_reads_both_formats_and_keeps_them(...)
```

- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Implement the `crypto.py` changes, then the `rotation.py` changes.**
- [ ] **Step 4: Run** `... uv run pytest src/backend/tests/unit/services/secrets src/backend/tests/unit/test_sso_secrets.py <script test module> -v`. Expected: pass.
- [ ] **Step 5: Commit.** `feat(secrets): read both formats in the offline tools and report values by format`

### Task 8: `reencrypt`, `audit --require-format`, and `rotate --encryption-format`

**Files:**
- Modify: `src/backend/base/langflow/services/secrets/online.py`, `src/backend/base/langflow/cli/secrets.py`
- Test: `src/backend/tests/unit/services/secrets/test_online_reencrypt.py`, `src/backend/tests/unit/cli/test_secrets_cli.py`

**Interfaces:**
- Consumes: `off_format`, `_Opened.encryption_format`, `encrypt_with_key(..., encryption_format)`.
- Produces:

```python
# online.py
@dataclass
class ReencryptReport: passes; reencrypted; misses; encryption_format: str; audit: AuditReport
def reencrypt(*, engine, active_key, fallback_keys, encryption_format: str, participants=(), batch_size=200, max_passes=3)
# cli/secrets.py
class EncryptionFormat(str, Enum): AES_256_GCM = "aes-256-gcm"; FERNET = "fernet"
```

- `_replacement` rewrites a value when a fallback opens it, or when its location's codec is `fernet` and its format is not the target. It writes with the active key in the target format. `reencrypted` counts every value rewritten.
- `reencrypt` accepts an empty `fallback_keys`.
- `reencrypt` command: `--encryption-format` is required and has no default and no environment variable. New flag `--no-fallback-keys`. Exactly one of `--no-fallback-keys` and `--expect-fallback-key-id` must be given, else `typer.BadParameter`. With `--no-fallback-keys`, a non-empty fallback list in the variable `--fallback-keys-env` names is a `RotationError` whose message names the variable and no key. Exit 1 when `audit.under_fallback > 0` or `off_format(audit, target) > 0`.
- `audit` command: new option `--require-format`. Exit 1 when its existing rule says so, or when `off_format(report, format) > 0`. `by_format` and `missing_key_ids` are always in the output, including when no fallback is configured.
- `rotate` command: new optional `--encryption-format`, passed to `rotate()`.

- [ ] **Step 1: Write the failing tests.**

```python
# test_online_reencrypt.py
def test_converts_a_fernet_value_under_the_active_key(...): # target aes-256-gcm, no fallbacks
def test_converts_back_to_fernet(...)
def test_moves_key_and_format_in_one_write(...): # a Fernet value under a fallback
def test_json_row_with_mixed_formats_and_keys_is_one_write(...)
def test_leaves_a_value_already_right(...); def test_never_converts_an_sso_value(...)
def test_leaves_a_malformed_v2_value_untouched_and_reports_the_row(...)
def test_report_names_the_target_format(...)
def test_compare_and_swap_miss_during_a_format_conversion(...): # as the existing miss test
# test_secrets_cli.py
def test_reencrypt_refuses_without_encryption_format(...): # exit 2, even with LANGFLOW_SECRET_KEY_MODE=legacy
def test_reencrypt_requires_exactly_one_fallback_choice(...): # neither, and both
def test_reencrypt_no_fallback_keys_refuses_when_the_variable_lists_a_key(...)
def test_reencrypt_exit_code_counts_off_format_values(...)
def test_audit_always_reports_by_format_and_missing_key_ids(...)
@pytest.mark.parametrize("fmt", ["aes-256-gcm", "fernet"])
def test_audit_require_format_exit_codes(fmt, ...): # 0 when clean, 1 with one value in the other format
def test_audit_require_format_ignores_sso_values(...)
def test_audit_require_format_with_require_active_needs_both(...)
def test_rotate_passes_encryption_format(...); def test_no_command_output_contains_a_key_or_value(...)
```

- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Implement `online.py`, then the three commands.**
- [ ] **Step 4: Update the existing `reencrypt` tests** to pass `--encryption-format`. A test about moving keys only passes the format its seeded values already have.
- [ ] **Step 5: Run both files.** Expected: pass.
- [ ] **Step 6: Commit.** `feat(cli): convert stored values between formats and prove which format is stored`

### Task 9: Instance migration settings

**Files:**
- Modify: `src/backend/base/langflow/api/utils/migration_target.py`, `api/utils/migration_copies.py`, `api/v1/migration.py` (`_start_settings`)
- Test: the existing test modules for those three files (`src/backend/tests/unit/api/v1/test_migration_copy_runs.py` and its neighbors)

**Interfaces:**
- `start_settings(..., token_signing_key: bool = False, legacy_mode: bool = False)`. Both are keyword arguments. `_start_settings` passes `bool(auth.TOKEN_SIGNING_KEY.get_secret_value())` and `auth.SECRET_KEY_MODE == "legacy"`.
- Right after the `LANGFLOW_SECRET_KEY` entry: `add("LANGFLOW_TOKEN_SIGNING_KEY", "<token-signing key>", fill=True)` when `token_signing_key`, then `add("LANGFLOW_SECRET_KEY_MODE", "legacy")` when `legacy_mode`.
- `LANGFLOW_SECRET_KEY_MODE` joins the kept names in both scrubbed environments: `_SOURCE_SETTINGS` in `migration_copies.py` and the `keep=` tuple in `migration_target.py`. No token-signing variable is kept.

- [ ] **Step 1: Write the failing tests.**

```python
def test_start_settings_lists_the_token_signing_key_to_fill(...): # entry follows LANGFLOW_SECRET_KEY, fill is True
def test_start_settings_lists_legacy_mode(...); def test_start_settings_adds_neither_by_default(...)
def test_start_settings_holds_no_key_material(...)
def test_scrubbed_environments_keep_the_mode_and_drop_token_signing_keys(...)
```

- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the migration test modules.** Expected: pass.
- [ ] **Step 5: Commit.** `feat(migration): carry the key mode and token-signing key to a new instance`

### Task 10: Rolling upgrade and downgrade tests

**Files:**
- Create: `src/backend/tests/unit/services/secrets/test_rolling_upgrade.py`
- Modify: `src/backend/tests/unit/services/secrets/conftest.py` (shared stand-in)

No product code. A failure here is a bug in Tasks 3 to 8; fix it there.

**Interfaces:**
- Produces a test helper `ReleasedVersion(secret_key)` in `conftest.py` that behaves as Langflow 1.14 does: `encrypt` writes Fernet with the key; `decrypt_api_key` returns any value not starting with `gAAAAA` unchanged; `sign` is `jwt.encode(payload, key, "HS256")` with no `kid`; `verify` is `jwt.decode(token, key, algorithms=["HS256"])`; the maintenance signature uses the key directly.

- [ ] **Step 1: Write the tests,** in the style of `test_rolling_rotation.py`, with one shared database:

```python
def test_hold_step_released_and_legacy_processes_read_and_verify_each_other(...)
def test_release_step_legacy_and_derived_processes_read_and_verify_each_other(...)
def test_convert_then_prove(...): # reencrypt to aes-256-gcm, then audit --require-format aes-256-gcm exits 0
def test_tokens_from_before_the_release_step_still_verify_after_it(...)
def test_skipping_the_hold_step_is_unsafe(...): # ReleasedVersion returns a derived process's value as "plaintext"
def test_downgrade_path(...): # legacy mode, reencrypt to fernet, audit --require-format fernet, ReleasedVersion reads all
def test_downgrade_audit_catches_a_late_write_back(...): # a v2 field restored after the first audit fails the second
def test_rotation_in_derived_mode(...): # the four rotation steps of test_rolling_rotation.py with v2 values
```

- [ ] **Step 2: Run them.** `... uv run pytest src/backend/tests/unit/services/secrets/test_rolling_upgrade.py -v`. Expected: pass. Fix product code in the owning task's files if not.
- [ ] **Step 3: Commit.** `test(secrets): cover the rolling upgrade and the path back`

### Task 11: Documentation

**Files:**
- Modify: `docs/docs/Deployment/rotate-keys.mdx`, `docs/docs/Develop/configuration-cli.mdx`, `docs/docs/Develop/api-keys-and-authentication.mdx`, `docs/docs/Develop/memory.mdx`, `docs/docs/Deployment/deployment-prod-best-practices.mdx`, `docs/features/zero-downtime-key-rotation.md` (status line only)

Do not touch `docs/versioned_docs/`, `docs/static/llms*`, or any `/next` path. Link between pages with relative file paths. Follow the Google developer documentation style guide.

- [ ] **Step 1: `rotate-keys.mdx`.** Add the three runbooks from the spec's "Upgrade and key-separation runbooks" with their exact commands, the weekly-rotation note, the backups note, and the warning that a released version must never run beside a process in `derived` mode.
- [ ] **Step 2: `configuration-cli.mdx`.** Add `reencrypt --encryption-format` (required) and `--no-fallback-keys`, `audit --require-format` with the `by_format` and `missing_key_ids` fields, and `rotate --encryption-format`.
- [ ] **Step 3: `api-keys-and-authentication.mdx`.** Document `LANGFLOW_SECRET_KEY_MODE`, `LANGFLOW_TOKEN_SIGNING_KEY`, and `LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS`. Replace statements that credentials are Fernet-encrypted with AES-256-GCM, and state the two limits from the spec's security notes.
- [ ] **Step 4: `memory.mdx` and `deployment-prod-best-practices.mdx`.** Correct each sentence that names Fernet or AES-128 as the stored format.
- [ ] **Step 5: Feature note.** Change the status line to say both parts are implemented.
- [ ] **Step 6: Check.** `grep -rnE "Fernet|AES-128|128-bit" docs/docs` shows only sentences about the legacy format. `cd docs && yarn build` passes, or say plainly that it was not run.
- [ ] **Step 7: Commit.** `docs: document AES-256 encryption, key separation, and the upgrade runbooks`

### Task 12: Whole-branch verification

- [ ] **Step 1:** `make format_backend`
- [ ] **Step 2:** `make lint`. Expected: no diagnostic outside `ty-baseline.json`. Fix new ones; record none.
- [ ] **Step 3:** `LANGFLOW_CONFIG_DIR=$(mktemp -d) make unit_tests`. Record the pass, fail, and skip counts.
- [ ] **Step 4:** `cd src/lfx && uv run pytest tests/unit/services/settings -v`. Record the counts.
- [ ] **Step 5:** `grep -rnE '"gAAAA|startswith\("lf:v2' src/backend/base/langflow --include='*.py'`. Expected: matches only in `services/secrets/formats.py`, `services/secrets/rotation.py`, comments, and Alembic `d306e5c17c41`.
- [ ] **Step 6:** `grep -rnE "SECRET_KEY\.get_secret_value\(\)" src/backend/base/langflow --include='*.py'`. Each match is the keyring, a legacy use the spec lists, or a non-cryptographic use. List any other in the report.
- [ ] **Step 7:** Update the PR body: what the PR now does, and a Verification section with the commands above and the counts observed.
