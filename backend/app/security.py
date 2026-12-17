import base64
import hashlib
import re
import uuid
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken


_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_PG_URI_CRED_RE = re.compile(r"(postgres(?:ql)?(?:\+\w+)?://[^:/\s]+:)([^@\s]+)(@)")


def _build_fernet(secret_key: str) -> Fernet:
    digest = hashlib.sha256(secret_key.encode("utf-8")).digest()
    key = base64.urlsafe_b64encode(digest)
    return Fernet(key)


def encrypt_secret(plaintext: str, secret_key: str) -> str:
    """Encrypt a sensitive credential string with Fernet."""
    if not plaintext:
        return ""
    return _build_fernet(secret_key).encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(ciphertext: str, secret_key: str) -> str:
    """Decrypt a stored Fernet credential string."""
    if not ciphertext:
        return ""
    try:
        return _build_fernet(secret_key).decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Unable to decrypt stored credential; verify APP_SECRET_KEY.") from exc


def sanitize_filename(original_name: str) -> str:
    """Strip directory components and unsafe characters from an uploaded filename."""
    base = Path(original_name or "upload").name
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    if not cleaned:
        cleaned = "upload"
    return cleaned[:120]


def resolve_safe_upload_path(storage_dir: Path, sanitized_name: str) -> Path:
    """Generate a collision-free upload path guaranteed to remain inside storage_dir."""
    storage_root = storage_dir.resolve()
    storage_root.mkdir(parents=True, exist_ok=True)
    target = (storage_root / f"{uuid.uuid4().hex}_{sanitized_name}").resolve()
    if storage_root not in target.parents:
        raise ValueError("Unsafe file storage path rejected.")
    return target


def redact_sensitive(message: str, secret_values: list[str] | None = None) -> str:
    """Mask connection passwords or explicit secrets before logging or surfacing errors."""
    masked = _PG_URI_CRED_RE.sub(r"\1***\3", message or "")
    for secret in secret_values or []:
        if secret:
            masked = masked.replace(secret, "***")
    return masked
