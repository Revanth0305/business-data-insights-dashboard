from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import User
from app.security import decode_access_token


def get_current_user_optional(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User | None:
    """
    Resolve the authenticated User when a Bearer JWT is supplied.
    If AUTH_REQUIRED=true and the token is missing or invalid, raises 401.
    If AUTH_REQUIRED=false (single-user local mode), returns None when unauthenticated,
    or the User when signed in.
    """
    settings = get_settings()
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()

    if token:
        payload = decode_access_token(token, settings.app_secret_key)
        if not payload or not payload.get("sub"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired authentication token.",
            )
        user = db.get(User, payload["sub"])
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account not found.",
            )
        return user

    if settings.auth_required:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please sign in.",
        )
    return None


def ensure_source_access(source, user: User | None):
    """Verify the source exists and belongs to the signed-in user (or is an unowned local source)."""
    if not source:
        raise HTTPException(status_code=404, detail="Data source not found.")
    if source.owner_id and (not user or source.owner_id != user.id):
        raise HTTPException(status_code=403, detail="You do not have access to this data source.")
    return source


def ensure_report_access(report, user: User | None, require_owner: bool = False):
    """Verify report read/write permissions based on owner_id and private/shared visibility."""
    if not report:
        raise HTTPException(status_code=404, detail="Saved report not found.")
    if require_owner:
        if report.owner_id and (not user or report.owner_id != user.id):
            raise HTTPException(status_code=403, detail="Only the report owner can modify or delete this report.")
        return report
    if report.visibility != "shared" and report.owner_id and (not user or report.owner_id != user.id):
        raise HTTPException(status_code=403, detail="This report is private to its owner.")
    return report
