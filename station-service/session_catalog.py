"""Session descriptions and the database-backed session catalog.

The `station_sessions` table is the canonical list of sessions and their owners. Each
session directory under `sessions/` remains the source of raw media and analysis files.
Catalog rows are written at recording start and stop, after analysis status changes, and
by reconciliation, which backfills directories that have no row (for example, sessions
recorded before the catalog existed, or recorded while the database was unavailable).
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlalchemy import inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from auth.config import sqlite_path
from auth.db import engine
from auth.models import StationSession, User
from openpose_runner import OpenPoseRunnerError, SESSIONS_DIR, VIEWS, openpose_runner
from session_analysis_data import posture_summaries

logger = logging.getLogger(__name__)
STATION_ID_ENV = "STATION_ID"
RECORDING_STATUSES = {"recording", "completed", "completed_with_errors"}
ANALYSIS_STATUSES = {"pending", "processing", "complete", "failed"}


def _read_json(path: Path) -> dict[str, Any]:
    try:
        with path.open(encoding="utf-8") as handle:
            value = json.load(handle)
        if isinstance(value, dict):
            return value
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def session_metadata(session_dir: Path) -> dict[str, Any]:
    return _read_json(session_dir / "metadata.json")


def _recorded_at(metadata: dict[str, Any], path: Path) -> str:
    for key in ("started_at", "ended_at", "created_at"):
        value = metadata.get(key)
        if isinstance(value, str):
            try:
                datetime.fromisoformat(value)
                return value
            except ValueError:
                pass
    return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()


def session_detail(
    session_id: str,
    *,
    include_posture_summaries: bool = True,
) -> dict[str, Any]:
    session_dir = openpose_runner._session_dir(session_id)
    if not session_dir.is_dir():
        raise OpenPoseRunnerError(404, "Session not found.")
    metadata = session_metadata(session_dir)
    status = openpose_runner.get_status(session_id)
    views: dict[str, Any] = {}
    for view in VIEWS:
        raw = session_dir / "raw" / f"{view}.mp4"
        json_dir = session_dir / "openpose" / view / "json"
        analysis_dir = session_dir / "analysis" / view
        labeled = session_dir / "labeled-videos" / f"{view}_labeled.avi"
        if not (raw.is_file() or json_dir.is_dir() or analysis_dir.is_dir() or view in status.get("views", {})):
            continue
        plots_dir = analysis_dir / "plots"
        plots = [
            {"name": path.name, "url": f"/sessions/{quote(session_id)}/analysis/{view}/plots/{quote(path.name)}"}
            for path in sorted(plots_dir.glob("*.png"))
            if path.is_file() and path.stat().st_size > 0
        ] if plots_dir.is_dir() else []
        views[view] = {
            "analysis_status": status.get("views", {}).get(view, {}),
            "plots": plots,
            "summary": _read_json(analysis_dir / "summary.json") if (analysis_dir / "summary.json").is_file() else None,
            "labeled_video_available": labeled.is_file() and labeled.stat().st_size > 0,
        }
    detail = {
        "session_id": session_id,
        "metadata": metadata,
        "analysis_status": status,
        "available_views": list(views),
        "views": views,
    }
    if include_posture_summaries:
        detail["posture_summaries"] = posture_summaries(session_dir, metadata)
    return detail


def plot_path(session_id: str, view: str, filename: str) -> Path:
    if view not in VIEWS:
        raise OpenPoseRunnerError(404, "Plot not found.")
    session_dir = openpose_runner._session_dir(session_id)
    if not session_dir.is_dir() or filename != Path(filename).name or not filename.endswith(".png"):
        raise OpenPoseRunnerError(404, "Plot not found.")
    plots_dir = session_dir / "analysis" / view / "plots"
    path = (plots_dir / filename).resolve()
    if not path.is_relative_to(session_dir.resolve()) or path.parent != plots_dir.resolve() or not path.is_file():
        raise OpenPoseRunnerError(404, "Plot not found.")
    return path


# ---------------------------------------------------------------------------
# Database catalog
# ---------------------------------------------------------------------------

def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(timezone.utc)


def iso_time(value: datetime | None) -> str | None:
    if value is None:
        return None
    # SQLite returns naive values; everything is stored in UTC.
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def session_directory(session_id: str) -> Path | None:
    """The validated directory for a session ID, or None when the ID is not a valid name."""
    try:
        return openpose_runner._session_dir(session_id)
    except (OpenPoseRunnerError, OSError, ValueError, RuntimeError):
        return None


def _media_available(directory: Path, view: str) -> bool:
    video = directory / "raw" / f"{view}.mp4"
    try:
        return video.is_file() and video.stat().st_size > 0
    except OSError:
        return False


def _verified_owner(db: Session, session_id: str, metadata: dict[str, Any]) -> str | None:
    """Owner recorded by the station in metadata.json, kept only if that account exists."""
    owner = metadata.get("owner_user_id")
    if not isinstance(owner, str) or not owner:
        return None
    if db.get(User, owner) is None:
        logger.warning("Session %s names an unknown owner; cataloged as unassigned.", session_id)
        return None
    return owner


def sync_record(db: Session, session_id: str, *, owner_user_id: str | None = None) -> StationSession | None:
    """Create or refresh the catalog row from the session directory. Does not commit.

    Returns the existing row (or None) when the directory is absent. The owner is set
    only when the row is created: from `owner_user_id` (the
    authenticated user starting the recording) or else from the station-written
    metadata. An existing row's owner is never changed here.
    """
    record = db.get(StationSession, session_id)
    directory = session_directory(session_id)
    if directory is None or not directory.is_dir():
        return record
    # A directory without readable metadata is still cataloged, unowned (administrators only).
    metadata = session_metadata(directory)
    if record is None:
        record = StationSession(
            id=session_id,
            owner_user_id=owner_user_id or _verified_owner(db, session_id, metadata),
            station_id=os.environ.get(STATION_ID_ENV, "").strip() or None,
        )
        db.add(record)

    label = metadata.get("session_label")
    record.session_label = label[:500] if isinstance(label, str) else None
    recording_status = metadata.get("status")
    if recording_status not in RECORDING_STATUSES:
        recording_status = "unknown"
    # A recording found unfinished at startup stays interrupted.
    if not (record.recording_status == "interrupted" and recording_status == "recording"):
        record.recording_status = recording_status
    try:
        analysis_status = openpose_runner.get_status(session_id)["status"]
    except OpenPoseRunnerError:
        analysis_status = "unknown"
    record.analysis_status = analysis_status if analysis_status in ANALYSIS_STATUSES else "unknown"
    record.side_available = _media_available(directory, "side")
    record.rear_available = _media_available(directory, "rear")
    record.started_at = _parse_time(metadata.get("started_at")) or _parse_time(metadata.get("created_at"))
    record.completed_at = _parse_time(metadata.get("ended_at"))
    return record


def sync_and_commit(db: Session, session_id: str, *, owner_user_id: str | None = None) -> StationSession | None:
    """sync_record and commit; a concurrent insert of the same row is resolved by re-reading."""
    try:
        record = sync_record(db, session_id, owner_user_id=owner_user_id)
        db.commit()
        return record
    except IntegrityError:
        db.rollback()
        record = sync_record(db, session_id)
        db.commit()
        return record


def _session_directories() -> list[Path]:
    if not SESSIONS_DIR.is_dir():
        return []
    return [path for path in SESSIONS_DIR.iterdir() if path.is_dir() and not path.is_symlink()]


def backfill_missing(db: Session) -> None:
    """Add catalog rows for session directories that have none."""
    known = set(db.scalars(select(StationSession.id)))
    for path in _session_directories():
        if path.name not in known:
            sync_and_commit(db, path.name)


def reconcile(db: Session) -> None:
    """Refresh every catalog row from disk. At startup no recording can be active."""
    for path in _session_directories():
        sync_and_commit(db, path.name)
    db.execute(
        update(StationSession)
        .where(StationSession.recording_status == "recording")
        .values(recording_status="interrupted")
    )
    db.commit()


def catalog_ready() -> bool:
    """True when the migrated catalog table exists; never creates an empty SQLite file."""
    path = sqlite_path()
    if path is not None and not path.exists():
        return False
    return inspect(engine()).has_table(StationSession.__tablename__)


def reconcile_on_startup() -> None:
    try:
        if not catalog_ready():
            logger.warning("Session catalog table is missing. From station-service, run: python -m alembic upgrade head")
            return
        with Session(engine(), expire_on_commit=False) as db:
            reconcile(db)
    except Exception:
        logger.exception("Session catalog reconciliation failed; session files are unchanged.")


def on_analysis_status_saved(session_id: str) -> None:
    """openpose_runner status listener: mirror the new analysis status into the catalog."""
    if not catalog_ready():
        return
    with Session(engine(), expire_on_commit=False) as db:
        sync_and_commit(db, session_id)


def authorized_records(db: Session, user: User) -> list[StationSession]:
    query = select(StationSession)
    if user.role != "admin":
        query = query.where(StationSession.owner_user_id == user.id)
    return list(db.scalars(query))


def catalog_entry(record: StationSession, *, review_media_allowed: bool) -> dict[str, Any]:
    """One session-history row, combining the catalog with the files that are present."""
    directory = session_directory(record.id)
    local = directory is not None and directory.is_dir()
    metadata = session_metadata(directory) if local else {}
    detail = session_detail(record.id, include_posture_summaries=False) if local else None
    review_views = [
        view for view, available in (("side", record.side_available), ("rear", record.rear_available))
        if available and local and review_media_allowed
    ]
    return {
        "session_id": record.id,
        "owner_user_id": record.owner_user_id,
        "resident_or_study_id": metadata.get("resident_or_study_id"),
        "session_label": record.session_label,
        "recorded_at": _recorded_at(metadata, directory) if local else iso_time(record.started_at or record.created_at),
        "completed_at": iso_time(record.completed_at),
        "status": record.recording_status,
        "station_id": record.station_id,
        "analysis_status": detail["analysis_status"]["status"] if detail else record.analysis_status,
        "available_views": detail["available_views"] if detail else [],
        "plots_available": any(item["plots"] for item in detail["views"].values()) if detail else False,
        "side_available": record.side_available,
        "rear_available": record.rear_available,
        "local_files_available": local,
        "review_media_views": review_views,
        "review_media_available": bool(review_views),
    }


def list_catalog(db: Session, user: User, *, review_media_allowed: bool) -> list[dict[str, Any]]:
    backfill_missing(db)
    records = authorized_records(db, user)
    for record in records:
        if session_directory(record.id) is not None:
            sync_and_commit(db, record.id)
    entries = [catalog_entry(record, review_media_allowed=review_media_allowed) for record in records]
    entries.sort(
        key=lambda item: datetime.fromisoformat(item["recorded_at"]).timestamp() if item["recorded_at"] else 0,
        reverse=True,
    )
    return entries


def _write_metadata_owner(directory: Path, owner_user_id: str) -> None:
    metadata = session_metadata(directory)
    metadata["owner_user_id"] = owner_user_id
    temporary = directory / f"metadata.json.{uuid.uuid4().hex}.tmp"
    with temporary.open("x", encoding="utf-8") as handle:
        json.dump(metadata, handle, indent=2)
        handle.write("\n")
    temporary.replace(directory / "metadata.json")


def assign_owner(db: Session, record: StationSession, owner: User) -> None:
    """Assign an unowned (legacy) session. The catalog is canonical; metadata.json is a backup copy."""
    record.owner_user_id = owner.id
    db.commit()
    directory = session_directory(record.id)
    if directory is not None and directory.is_dir():
        try:
            _write_metadata_owner(directory, owner.id)
        except OSError:
            logger.exception("Assigned session=%s in the catalog, but metadata.json was not updated.", record.id)
