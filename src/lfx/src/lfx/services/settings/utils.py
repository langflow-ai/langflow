import functools
import os
import platform
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key
from filelock import FileLock

from lfx.log.logger import logger


class RSAKeyError(Exception):
    """Exception raised when RSA key operations fail."""


_keys_persisted: ContextVar[bool] = ContextVar("keys_persisted", default=True)


@contextmanager
def keys_not_persisted():
    """Build settings that read the key files in CONFIG_DIR and never write them.

    Settings save a provided key over its file and generate one when there is none.
    A read-only tool pointed at an existing instance must do neither: the file may
    be the only copy of that instance's key.
    """
    token = _keys_persisted.set(False)
    try:
        yield
    finally:
        _keys_persisted.reset(token)


def derive_public_key_from_private(private_key_pem: str) -> str:
    """Derive a public key from a private key PEM string.

    Args:
        private_key_pem: The private key in PEM format.

    Returns:
        str: The public key in PEM format.

    Raises:
        RSAKeyError: If the private key is invalid or cannot be processed.
    """
    try:
        private_key = load_pem_private_key(private_key_pem.encode(), password=None)
        return (
            private_key.public_key()
            .public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            .decode("utf-8")
        )
    except Exception as e:
        msg = f"Failed to derive public key from private key: {e}"
        logger.error(msg)
        raise RSAKeyError(msg) from e


def public_keys_match(public_key_pem: str, other_public_key_pem: str) -> bool:
    try:
        return load_pem_public_key(public_key_pem.encode()) == load_pem_public_key(other_public_key_pem.encode())
    except ValueError:
        return False


def generate_rsa_key_pair() -> tuple[str, str]:
    """Generate an RSA key pair for RS256 JWT signing.

    Returns:
        tuple[str, str]: A tuple of (private_key_pem, public_key_pem) as strings.
    """
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )

    private_key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")

    public_key_pem = (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )

    return private_key_pem, public_key_pem


def _get_windows_process_user_sid():
    """Return the SID of the user that owns the current process token.

    Resolving the user by name (``LookupAccountName("", GetUserName())``) is
    ambiguous: when the machine name equals the username, the bare name
    resolves to the machine-domain object (SidTypeDomain, no user RID), and a
    DACL granting only that SID locks the real user out of the file. The
    process token needs no name resolution and always yields the user SID.
    """
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    sid, _attributes = win32security.GetTokenInformation(token, win32security.TokenUser)
    return sid


def set_secure_permissions(file_path: Path) -> None:
    if platform.system() in {"Linux", "Darwin"}:  # Unix/Linux/Mac
        file_path.chmod(0o600)
    elif platform.system() == "Windows":
        import win32con
        import win32security

        user = _get_windows_process_user_sid()
        sd = win32security.GetFileSecurity(str(file_path), win32security.DACL_SECURITY_INFORMATION)
        dacl = win32security.ACL()

        # Set the new DACL for the file: read and write access for the owner, no access for everyone else
        dacl.AddAccessAllowedAce(
            win32security.ACL_REVISION,
            win32con.GENERIC_READ | win32con.GENERIC_WRITE,
            user,
        )
        sd.SetSecurityDescriptorDacl(1, dacl, 0)
        win32security.SetFileSecurity(str(file_path), win32security.DACL_SECURITY_INFORMATION, sd)
    else:
        logger.error("Unsupported OS")


def write_secret_to_file(path: Path, value: str) -> None:
    if not _keys_persisted.get():
        return
    with suppress(OSError, ValueError):
        if read_secret_from_file(path) == value:
            # A write empties the file first, and a process that reads it then generates a key.
            _restrict_kept_secret_file(path)
            return
    # Restrict the file before the new secret is in it: after the write, other accounts could read
    # the secret until the chmod. Empty it last: a start that finds it empty saves a key of its own.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        try:
            set_secure_permissions(path)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to set secure permissions on secret key")
        file.truncate()
        file.write(value)


def create_secret_file(path: Path, value: str) -> str:
    """Save a generated secret, unless path already holds one, and return the one in use.

    Processes that start together on an empty CONFIG_DIR each generate a secret. The first
    to take the lock saves its own, and the others use the one they then find in the file.
    """
    if not _keys_persisted.get():
        return value
    with FileLock(f"{path}.lock"):
        if path.exists() and (secret := read_secret_from_file(path)):
            _restrict_kept_secret_file(path)
            return secret
        write_secret_to_file(path, value)
    return value


def read_secret_from_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except PermissionError:
        if platform.system() != "Windows":
            raise
        # Self-heal files whose DACL was written by a version affected by the
        # machine-name/username collision: the file owner keeps implicit
        # WRITE_DAC, so the ACL can be rewritten even with no read access.
        logger.warning(f"Permission denied reading secret file at {path}; rewriting its ACL and retrying")
        set_secure_permissions(path)
        return path.read_text(encoding="utf-8")


def write_public_key_to_file(path: Path, value: str) -> None:
    """Write a public key to file with appropriate permissions (0o644).

    Public keys can be readable by others but should only be writable by owner.

    Args:
        path: The file path to write to.
        value: The public key content.
    """
    if not _keys_persisted.get():
        return
    path.write_text(value, encoding="utf-8")
    try:
        if platform.system() in {"Linux", "Darwin"}:
            path.chmod(0o644)
    except Exception:  # noqa: BLE001
        logger.exception("Failed to set permissions on public key file")


def write_rsa_key_files_if_changed(
    private_key_path: Path, public_key_path: Path, private_key_pem: str, public_key_pem: str
) -> None:
    if not _keys_persisted.get():
        # Nothing may be written, so there is nothing to compare. Reading the key
        # files here would only fail a read-only tool on a file it does not need.
        return
    if not private_key_path.exists() or read_secret_from_file(private_key_path).split() != private_key_pem.split():
        write_secret_to_file(private_key_path, private_key_pem)
    else:
        _restrict_kept_secret_file(private_key_path)
    try:
        if public_key_path.exists() and public_keys_match(public_key_path.read_text(encoding="utf-8"), public_key_pem):
            return
        write_public_key_to_file(public_key_path, public_key_pem)
    except (OSError, ValueError) as e:
        _warn_stale_public_key_file(public_key_path, private_key_path, str(e))


@functools.cache
def _warn_stale_public_key_file(public_key_path: Path, private_key_path: Path, error: str) -> None:
    logger.warning(
        f"Could not check or update {public_key_path} ({error}). "
        f"Langflow verifies tokens with the public key derived from {private_key_path}, "
        "so only outside verifiers that read this file are affected."
    )


def _restrict_kept_secret_file(path: Path) -> None:
    """Remove group and other access from a secret file that is kept as is.

    Writing a secret file sets its permissions. A file that already holds the key in
    use is not written, so a copy placed with loose permissions would stay readable
    by other users. A file that cannot be changed, such as one on a read-only mount,
    logs one warning and does not stop startup.
    """
    if not _keys_persisted.get():
        return
    try:
        if platform.system() != "Windows" and not path.stat().st_mode & 0o077:
            return
        set_secure_permissions(path)
    except Exception as e:  # noqa: BLE001
        _warn_loose_secret_file(path, str(e))


@functools.cache
def _warn_loose_secret_file(path: Path, error: str) -> None:
    logger.warning(f"Could not restrict access to {path} ({error}). Other users on this host may be able to read it.")
