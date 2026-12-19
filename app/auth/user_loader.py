"""Flask-Login user-session lookup."""

from database import db

from ..models import User


def load_user(user_id: str) -> User | None:
    """Load a session user from its signed, serialized primary key."""
    if not user_id.isdecimal():
        return None
    user = db.session.get(User, int(user_id))
    return user if user is not None and user.is_active else None
