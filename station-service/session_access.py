"""Authorize access to station-local session records and media.

Ownership comes from the `station_sessions` catalog. A resident may open only rows whose
`owner_user_id` is their own user ID; administrators may open every row, including legacy
rows without an owner. Every denial returns the same 404 so session IDs cannot be probed.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException

from auth.db import Database
from auth.models import StationSession
from auth.security import Authenticated, Identity
from session_catalog import session_directory, sync_and_commit


@dataclass(frozen=True)
class SessionAccess:
    session_id: str
    directory: Path
    identity: Identity
    record: StationSession


def require_session_access(session_id: str, identity: Authenticated, db: Database) -> SessionAccess:
    not_found = HTTPException(status_code=404, detail="Session not found.")
    directory = session_directory(session_id)
    if directory is None or not directory.is_dir():
        raise not_found
    record = db.get(StationSession, session_id)
    if record is None:
        # A directory not yet cataloged: backfill from its station-written metadata.
        record = sync_and_commit(db, session_id)
    if record is None or (identity.user.role != "admin" and record.owner_user_id != identity.user.id):
        raise not_found
    db.expunge(record)
    # Frame and media requests must not hold a database connection open.
    db.rollback()
    return SessionAccess(session_id, directory, identity, record)


AccessibleSession = Annotated[SessionAccess, Depends(require_session_access)]
