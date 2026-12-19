from functools import wraps
import hmac
import secrets
from urllib.parse import urlparse
from flask import abort, g, redirect, request, session, url_for


VALID_ROLES = ("admin", "user")


def get_csrf_token() -> str:
    """Return the per-session CSRF token, generating one if needed."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def validate_csrf_token() -> bool:
    """Verify the submitted CSRF token against the session token."""
    expected = session.get("_csrf_token")
    submitted = request.form.get("csrf_token", "")
    if not expected or not submitted:
        return False
    return hmac.compare_digest(expected, submitted)


def is_safe_redirect_target(target: str | None) -> bool:
    """Allow only safe local relative paths starting with a single '/'."""
    if not target:
        return False
    if "\\" in target:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in target):
        return False
    if not target.startswith("/") or target.startswith("//"):
        return False
    parsed = urlparse(target)
    return parsed.scheme == "" and parsed.netloc == ""


def login_required(view):
    """Require an authenticated user; redirect anonymous requests to /login."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if getattr(g, "current_user", None) is None:
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def roles_required(*roles: str):
    """Require an authenticated user whose role is in `roles` (HTTP 403 otherwise)."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = getattr(g, "current_user", None)
            if user is None:
                return redirect(url_for("login", next=request.path))
            if user.get("role") not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator
