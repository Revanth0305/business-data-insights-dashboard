import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
import uuid
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken
import jwt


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


def hash_password(password: str) -> str:
    """Hash a user password using PBKDF2-HMAC-SHA256 with a random 16-byte salt."""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"pbkdf2_sha256$120000${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored PBKDF2-HMAC-SHA256 hash."""
    try:
        scheme, iters_str, salt, digest_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iters_str))
        return hmac.compare_digest(dk.hex(), digest_hex)
    except Exception:
        return False


def create_access_token(user_id: str, email: str, secret_key: str, exp_minutes: int = 1440) -> str:
    """Issue a signed HS256 JWT access token."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "email": email,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=exp_minutes)).timestamp()),
    }
    return jwt.encode(payload, secret_key, algorithm="HS256")


def decode_access_token(token: str, secret_key: str) -> dict | None:
    """Validate and decode a signed JWT access token; returns None if invalid or expired."""
    try:
        return jwt.decode(token, secret_key, algorithms=["HS256"])
    except Exception:
        return None
