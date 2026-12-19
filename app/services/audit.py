"""Small safe writer for the existing append-oriented ActivityLog table."""
from __future__ import annotations

from typing import Any

from database import db
from ..models import ActivityLog


_SAFE_DETAIL_KEYS = {
    "role", "previous_role", "is_active", "previous_is_active", "reason",
    "file_format", "row_count", "file_size_bytes", "report_type", "file_format_out",
    "remote_fingerprint", "account_fingerprint", "status", "target_user_id",
    "cleaning_operation_count",
}


def write_audit(action: str, *, actor_id: int | None = None,
                entity_type: str | None = None, entity_id: int | str | None = None,
                workspace_id: int | None = None, details: dict[str, Any] | None = None) -> ActivityLog:
    """Stage a log entry, retaining only explicitly approved non-secret metadata."""
    safe_details = {}
    for key, value in (details or {}).items():
        if key not in _SAFE_DETAIL_KEYS or value is None:
            continue
        if isinstance(value, (bool, int, float)):
            safe_details[key] = value
        elif isinstance(value, str):
            safe_details[key] = value[:160]
    record = ActivityLog(
        user_id=actor_id,
        workspace_id=workspace_id,
        action=action[:100],
        entity_type=(entity_type[:80] if entity_type else None),
        entity_id=(str(entity_id)[:64] if entity_id is not None else None),
        details_json=safe_details or None,
    )
    db.session.add(record)
    return record
