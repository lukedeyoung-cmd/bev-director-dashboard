"""Authorization helpers: the app's first role checks (OD-6).

Two gates, kept deliberately small:

- `role_required` — a view decorator for management-only surfaces (the
  ordering settings page). Login first, then role; a wrong role is a 403,
  never a silent render.
- `can_access_venue` — the role + venue-scoping check for a single venue's
  ordering page. Admin/leadership see every venue; a bar_manager sees only
  the venue their account is bound to; nobody else sees anything.

Every future feature that scopes by venue or role reuses these instead of
growing a second authorization dialect.
"""

import uuid
from collections.abc import Callable
from functools import wraps

from flask import abort
from flask_login import current_user, login_required

MANAGEMENT_ROLES = ("admin", "leadership")


def role_required(*roles: str) -> Callable:
    """Gate a view on login plus membership in `roles` (403 otherwise)."""

    def decorator(view: Callable) -> Callable:
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    return decorator


def can_access_venue(user, venue_id: uuid.UUID) -> bool:
    """May `user` see this venue's ordering page?"""
    if user.role in MANAGEMENT_ROLES:
        return True
    return user.role == "bar_manager" and user.venue_id == venue_id
