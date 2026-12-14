from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, StrictStr, field_validator
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

import openpose_runner as openpose_runner_module
import session_catalog
from auth.config import allowed_web_origins
from auth.db import Database
from auth.models import StationSession, User
from auth.routes import router as auth_router
from auth.security import AdminUser, Authenticated, StationUser, require_station
from cameras import camera_inventory, stream_camera_preview
from openpose_runner import OpenPoseRunnerError, openpose_runner
from session_access import AccessibleSession
from session_catalog import list_catalog, plot_path, session_detail
from session_analysis_data import AnalysisDataError, metric_time_series, saved_video_frame
from session_manager import SessionError, session_manager
from station_cameras import is_stable_camera_id, station_camera_manager

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await asyncio.to_thread(session_catalog.reconcile_on_startup)
    openpose_runner_module.status_listeners.append(session_catalog.on_analysis_status_saved)
    await asyncio.to_thread(station_camera_manager.start)
    try:
        yield
    finally:
        openpose_runner_module.status_listeners.remove(session_catalog.on_analysis_status_saved)
        await asyncio.to_thread(session_manager.shutdown)
        await asyncio.to_thread(station_camera_manager.shutdown)


app = FastAPI(title="Station Service", version="0.1.0", lifespan=lifespan)
app.include_router(auth_router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_web_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def prevent_shared_response_caching(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, error: RequestValidationError):
    if request.url.path.startswith(("/auth/", "/admin/")):
        return JSONResponse(status_code=422, content={"detail": "Check the required fields and try again."})
    return await request_validation_exception_handler(request, error)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/openpose/status")
def get_openpose_status(_identity: StationUser) -> dict[str, Any]:
    return openpose_runner.backend_status()


@app.get("/cameras")
def get_cameras(_identity: StationUser) -> dict[str, list[dict[str, Any]]]:
    return {"cameras": camera_inventory()}


@app.get("/cameras/diagnostics", response_class=PlainTextResponse)
def get_camera_diagnostics(_identity: StationUser) -> str:
    from camera_diagnostics import diagnostic_report

    report, _ = diagnostic_report(station_camera_manager)
    return report


@app.get("/cameras/{camera_id}/preview")
async def get_camera_preview(camera_id: str, request: Request, _identity: StationUser):
    return await stream_camera_preview(camera_id, request)


@app.post("/cameras/rescan")
def rescan_cameras(_identity: StationUser) -> dict[str, list[dict[str, Any]]]:
    return {"cameras": station_camera_manager.rescan(reason="explicit")}


@app.get("/camera-config")
def get_camera_config(_identity: StationUser) -> dict[str, Any]:
    config = station_camera_manager.get_camera_config()
    side_camera_id = config.get("side_camera_id")
    rear_camera_id = config.get("rear_camera_id")
    duplicate_assignment = side_camera_id is not None and side_camera_id == rear_camera_id
    config["needs_attention"] = {
        "side": (
            side_camera_id is not None
            and not is_stable_camera_id(side_camera_id)
        ) or duplicate_assignment,
        "rear": (
            rear_camera_id is not None
            and not is_stable_camera_id(rear_camera_id)
        ) or duplicate_assignment,
    }
    return config


class SessionStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_label: str

    @field_validator("session_label")
    @classmethod
    def strip_session_label(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("This field cannot be empty.")
        return normalized


def _catalog(db: Database, session_id: str, *, owner_user_id: str | None = None) -> None:
    """Record a lifecycle change. A database failure never affects the recorded files:
    metadata.json keeps the station-written owner, and reconciliation backfills the row."""
    try:
        session_catalog.sync_and_commit(db, session_id, owner_user_id=owner_user_id)
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Could not update the session catalog for session=%s", session_id)


@app.post("/sessions/start")
def start_session(request: SessionStartRequest, identity: StationUser, db: Database) -> dict[str, Any]:
    try:
        result = session_manager.start(identity.user.id, request.session_label)
    except SessionError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error
    _catalog(db, result["session_id"], owner_user_id=identity.user.id)
    return result


@app.post("/sessions/stop")
def stop_session(identity: StationUser, db: Database) -> dict[str, Any]:
    try:
        owner = None if identity.user.role == "admin" else identity.user.id
        result = session_manager.stop(owner_user_id=owner)
    except SessionError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error
    try:
        result["analysis_status"] = openpose_runner.start(result["session_id"])
    except OpenPoseRunnerError as error:
        logger.exception("Could not launch analysis for saved session=%s", result["session_id"])
        result["analysis_status"] = openpose_runner.mark_start_failed(
            result["session_id"],
            "Analysis could not be started. Check the station service log.",
        )
    _catalog(db, result["session_id"])
    return result


@app.get("/sessions/current")
def get_current_session(identity: StationUser) -> dict[str, Any]:
    owner = None if identity.user.role == "admin" else identity.user.id
    return session_manager.current(owner_user_id=owner)


def _owner_emails(db: Database, owner_ids: set[str]) -> dict[str, str]:
    if not owner_ids:
        return {}
    return dict(db.execute(select(User.id, User.email).where(User.id.in_(owner_ids))).all())


@app.get("/sessions")
def get_sessions(identity: Authenticated, db: Database) -> dict[str, Any]:
    """Residents receive only sessions they own; administrators receive every session."""
    sessions = list_catalog(db, identity.user, review_media_allowed=identity.kind == "browser")
    if identity.user.role == "admin":
        emails = _owner_emails(db, {entry["owner_user_id"] for entry in sessions if entry["owner_user_id"]})
        for entry in sessions:
            entry["owner_email"] = emails.get(entry["owner_user_id"])
    return {"sessions": sessions}


class SessionOwnerAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_user_id: StrictStr


@app.put("/admin/sessions/{session_id}/owner")
def assign_session_owner(
    session_id: str, assignment: SessionOwnerAssignment, _admin: AdminUser, db: Database,
) -> dict[str, Any]:
    """Assign a legacy session that has no owner. Owned sessions are never reassigned here."""
    record = db.get(StationSession, session_id)
    if record is None and session_catalog.session_directory(session_id) is not None:
        record = session_catalog.sync_and_commit(db, session_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    if record.owner_user_id is not None:
        raise HTTPException(status_code=409, detail="This session already has an owner.")
    owner = db.get(User, assignment.owner_user_id)
    if owner is None or not owner.is_active:
        raise HTTPException(status_code=400, detail="Choose an existing active account.")
    session_catalog.assign_owner(db, record, owner)
    return {"session_id": record.id, "owner_user_id": owner.id, "owner_email": owner.email}


@app.get("/sessions/{session_id}")
def get_session(session: AccessibleSession, db: Database) -> dict[str, Any]:
    try:
        detail = session_detail(session.session_id)
    except OpenPoseRunnerError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error
    record = session.record
    detail.update({
        "owner_user_id": record.owner_user_id,
        "session_label": record.session_label,
        "status": record.recording_status,
        "completed_at": session_catalog.iso_time(record.completed_at),
        "station_id": record.station_id,
    })
    if session.identity.user.role == "admin":
        detail["owner_email"] = _owner_emails(db, {record.owner_user_id} if record.owner_user_id else set()).get(
            record.owner_user_id
        )
    review_views = []
    if session.identity.kind == "browser":
        for view in detail["available_views"]:
            video = session.directory / "raw" / f"{view}.mp4"
            if video.is_file() and video.stat().st_size > 0:
                review_views.append(view)
    detail["review_media_views"] = review_views
    detail["review_media_available"] = bool(review_views)
    return detail


@app.get("/sessions/{session_id}/analysis/{view}/plots/{filename}")
def get_analysis_plot(session: AccessibleSession, view: str, filename: str) -> FileResponse:
    require_station(session.identity)
    try:
        path = plot_path(session.session_id, view, filename)
    except OpenPoseRunnerError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error
    return FileResponse(path, media_type="image/png")


@app.get("/sessions/{session_id}/analysis/metrics/{metric}")
def get_session_metric_time_series(session: AccessibleSession, metric: str) -> dict[str, Any]:
    try:
        return metric_time_series(session.directory, metric)
    except AnalysisDataError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error


@app.get("/sessions/{session_id}/analysis/frame")
def get_session_analysis_frame(
    session: AccessibleSession,
    view: str,
    frame: int | None = Query(None, ge=0),
    time_seconds: float | None = Query(None, ge=0, allow_inf_nan=False),
) -> Response:
    require_station(session.identity)
    try:
        image = saved_video_frame(session.directory, view, frame, time_seconds=time_seconds)
        return Response(content=image, media_type="image/jpeg")
    except AnalysisDataError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error


@app.post("/sessions/{session_id}/analysis/{view}/retry")
def retry_posture_analysis(session: AccessibleSession, view: str, db: Database) -> dict[str, Any]:
    require_station(session.identity)
    try:
        status = openpose_runner.retry_posture(session.session_id, view)
    except OpenPoseRunnerError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error
    _catalog(db, session.session_id)
    return status


@app.get("/sessions/{session_id}/analysis-status")
def get_analysis_status(session: AccessibleSession) -> dict[str, Any]:
    try:
        return openpose_runner.get_status(session.session_id)
    except OpenPoseRunnerError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error


@app.post("/sessions/{session_id}/analyze")
def analyze_session(session: AccessibleSession, db: Database) -> dict[str, Any]:
    require_station(session.identity)
    try:
        status = openpose_runner.start(session.session_id)
    except OpenPoseRunnerError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error
    _catalog(db, session.session_id)
    return status


class CameraConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    side_camera_id: StrictStr | None = None
    rear_camera_id: StrictStr | None = None

    @field_validator("side_camera_id", "rear_camera_id")
    @classmethod
    def validate_camera_id(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Camera IDs must be non-empty stable device IDs or null.")
        return value


@app.put("/camera-config")
def save_camera_config(config: CameraConfigUpdate, _identity: StationUser) -> dict[str, Any]:
    side_camera_id = config.side_camera_id
    rear_camera_id = config.rear_camera_id

    if side_camera_id is not None and rear_camera_id is not None and side_camera_id == rear_camera_id:
        raise HTTPException(status_code=400, detail="Side and Rear cameras must be different.")

    try:
        saved = station_camera_manager.set_assignments(side_camera_id, rear_camera_id)
    except KeyError as error:
        raise HTTPException(
            status_code=409,
            detail="The selected physical camera is not in the current inventory. Rescan and reassign it.",
        ) from error
    return saved
