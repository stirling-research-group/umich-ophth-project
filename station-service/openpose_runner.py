from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from analysis_status_store import (
    InvalidAnalysisStatusError,
    read_status,
    update_status,
    write_status,
)
from posture_analysis_runner import run_posture_analysis


logger = logging.getLogger(__name__)
STATION_DIR = Path(__file__).resolve().parent
REPO_ROOT = STATION_DIR.parent
SESSIONS_DIR = STATION_DIR / "sessions"
OPENPOSE_SCRIPTS = {
    "cpu": REPO_ROOT / "openpose-pipeline" / "run_openpose_cpu.ps1",
    "wsl": REPO_ROOT / "openpose-pipeline" / "run_openpose_wsl.ps1",
}
VIEWS = ("side", "rear")
# Installation paths used by the wrappers above (test_openpose_readiness checks they agree).
CPU_OPENPOSE_EXE = REPO_ROOT / "openpose-pipeline" / "openpose" / "bin" / "OpenPoseDemo.exe"
CPU_BODY25_MODEL = REPO_ROOT / "openpose-pipeline" / "openpose" / "models" / "pose" / "body_25" / "pose_iter_584000.caffemodel"
WSL_OPENPOSE_EXE = "~/openpose/build/examples/openpose/openpose.bin"
WSL_BODY25_MODEL = "~/openpose/models/pose/body_25/pose_iter_584000.caffemodel"
_WSL_MISSING_EXE = 3
_WSL_MISSING_MODEL = 4
# Called with the session ID after analysis_status.json changes; failures are logged, never raised.
status_listeners: list[Callable[[str], None]] = []


def _notify_status_listeners(session_id: str) -> None:
    for listener in list(status_listeners):
        try:
            listener(session_id)
        except Exception:
            logger.exception("Analysis status listener failed for session=%s", session_id)


class OpenPoseRunnerError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _backend_result(backend: str, state: str, *, wrapper_exists: bool = True, error: str | None = None,
                    **extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "backend": backend, "state": state, "ready": state == "ready", "wrapper_exists": wrapper_exists, **extra,
    }
    if error is not None:
        result["error"] = error
    return result


def _timestamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class OpenPoseRunner:
    def __init__(self) -> None:
        self._guard = threading.RLock()
        self._jobs: set[str] = set()

    def backend_status(self) -> dict[str, Any]:
        """Report whether the configured backend can launch, without running inference.

        state is "ready", "not_configured" (wrapper, executable or BODY_25 model missing,
        or an unknown backend name) or "unavailable" (WSL could not start or respond).
        """
        configured_backend = os.environ.get("OPENPOSE_BACKEND", "cpu").strip().lower()
        if configured_backend not in OPENPOSE_SCRIPTS:
            return _backend_result(
                configured_backend, "not_configured", wrapper_exists=False,
                error="OPENPOSE_BACKEND must be either 'cpu' or 'wsl'.",
            )
        if not OPENPOSE_SCRIPTS[configured_backend].is_file():
            return _backend_result(
                configured_backend, "not_configured", wrapper_exists=False,
                error="The configured OpenPose wrapper is missing.",
            )
        if configured_backend == "cpu":
            missing = [label for label, path in (
                ("OpenPose executable", CPU_OPENPOSE_EXE), ("BODY_25 model", CPU_BODY25_MODEL),
            ) if not path.is_file()]
            if missing:
                return _backend_result(
                    "cpu", "not_configured",
                    error=f"CPU OpenPose is not installed: {' and '.join(missing)} not found under openpose-pipeline/openpose.",
                )
            return _backend_result("cpu", "ready")

        check = (
            f"test -x {WSL_OPENPOSE_EXE} || exit {_WSL_MISSING_EXE}; "
            f"test -f {WSL_BODY25_MODEL} || exit {_WSL_MISSING_MODEL}"
        )
        try:
            completed = subprocess.run(
                ["wsl.exe", "bash", "-lc", check],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            completed = None
        if completed is None or completed.returncode not in {0, _WSL_MISSING_EXE, _WSL_MISSING_MODEL}:
            return _backend_result(
                "wsl", "unavailable", wsl_available=False,
                error="WSL is unavailable or could not start its configured distribution.",
            )
        if completed.returncode == _WSL_MISSING_EXE:
            return _backend_result(
                "wsl", "not_configured", wsl_available=True,
                error=f"WSL OpenPose is not installed: {WSL_OPENPOSE_EXE} not found.",
            )
        if completed.returncode == _WSL_MISSING_MODEL:
            return _backend_result(
                "wsl", "not_configured", wsl_available=True,
                error=f"WSL OpenPose BODY_25 model not found: {WSL_BODY25_MODEL}.",
            )
        return _backend_result("wsl", "ready", wsl_available=True)

    def get_status(self, session_id: str) -> dict[str, Any]:
        session_dir = self._session_dir(session_id)
        if not session_dir.is_dir():
            raise OpenPoseRunnerError(404, "Session not found.")
        try:
            status = read_status(session_dir / "analysis_status.json", views=VIEWS)
            return status
        except (OSError, json.JSONDecodeError, InvalidAnalysisStatusError) as error:
            detail = (
                "The session analysis status file is invalid."
                if isinstance(error, InvalidAnalysisStatusError)
                else "Could not read the session analysis status."
            )
            raise OpenPoseRunnerError(500, detail) from error

    def start(self, session_id: str) -> dict[str, Any]:
        backend_status = self.backend_status()
        backend = backend_status["backend"]
        if not backend_status["ready"]:
            detail = backend_status.get("error", "The configured OpenPose backend is not ready.")
            raise OpenPoseRunnerError(503, detail)

        session_dir = self._session_dir(session_id)
        if not session_dir.is_dir():
            raise OpenPoseRunnerError(404, "Session not found.")

        metadata_path = session_dir / "metadata.json"
        try:
            with metadata_path.open(encoding="utf-8") as handle:
                metadata = json.load(handle)
        except (OSError, json.JSONDecodeError) as error:
            raise OpenPoseRunnerError(500, "Could not read the saved session metadata.") from error
        if metadata.get("status") not in {"completed", "completed_with_errors"}:
            raise OpenPoseRunnerError(409, "Analysis can start only after recording has completed.")

        with self._guard:
            status = self.get_status(session_id)
            if session_id in self._jobs:
                raise OpenPoseRunnerError(409, "Analysis is already processing for this session.")
            if status["status"] == "processing":
                status.update({
                    "status": "failed",
                    "completed_at": _timestamp(),
                    "error": "The previous analysis worker did not finish. A retry was requested.",
                })
                self._persist_status(session_dir, status)
            if status["status"] == "complete":
                raise OpenPoseRunnerError(409, "Analysis is already complete for this session.")

            existing_views = {
                view: {"status": "pending", "openpose_status": "pending", "posture_status": "pending"}
                for view in VIEWS
                if (session_dir / "raw" / f"{view}.mp4").is_file()
            }
            started_status: dict[str, Any] = {
                "status": "processing",
                "stage": "openpose",
                "backend": backend,
                "started_at": _timestamp(),
                "completed_at": None,
                "error": None,
                "views": existing_views,
            }
            self._persist_status(session_dir, started_status, replace=True)
            self._jobs.add(session_id)
            worker = threading.Thread(
                target=self._run,
                args=(session_id, session_dir, started_status, OPENPOSE_SCRIPTS[backend]),
                name=f"openpose-{session_id}",
                daemon=True,
            )
            try:
                worker.start()
            except RuntimeError as error:
                self._jobs.discard(session_id)
                started_status.update({
                    "status": "failed",
                    "stage": None,
                    "completed_at": _timestamp(),
                    "error": "Could not start the analysis worker. See the session logs.",
                })
                self._persist_status(session_dir, started_status, replace=True)
                raise OpenPoseRunnerError(500, "Could not start session analysis.") from error
            return started_status

    def _run(
        self,
        session_id: str,
        session_dir: Path,
        status: dict[str, Any],
        wrapper_path: Path,
    ) -> None:
        logs_dir = session_dir / "logs"
        failures: list[str] = []
        try:
            logs_dir.mkdir(parents=True, exist_ok=True)
            for view in status["views"]:
                log_relative = f"logs/openpose_{view}.log"
                status["views"][view]["log"] = log_relative
                status["views"][view]["status"] = "processing"
                status["views"][view]["openpose_status"] = "processing"
                status["stage"] = "openpose"
                self._save_status(session_dir, status, view=view)
                try:
                    result = self._run_view(
                        session_dir,
                        view,
                        logs_dir / f"openpose_{view}.log",
                        status["backend"],
                        wrapper_path,
                    )
                    status["views"][view].update(result)
                    status["views"][view]["openpose_status"] = "complete"
                    status["views"][view]["posture_status"] = "processing"
                    status["stage"] = "posture_analysis"
                    self._save_status(session_dir, status, view=view)
                    try:
                        status["views"][view].update(run_posture_analysis(session_dir, view))
                        status["views"][view]["posture_status"] = "complete"
                        status["views"][view]["status"] = "complete"
                    except Exception as error:
                        summary = f"{view.title()} posture analysis failed: {error}"
                        logger.exception("Posture analysis failed for session=%s view=%s", session_id, view)
                        status["views"][view].update({
                            "status": "failed", "posture_status": "failed", "error": summary,
                        })
                        failures.append(summary)
                except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                    summary = f"{view.title()} analysis failed. See {log_relative}."
                    logger.exception("OpenPose failed for session=%s view=%s", session_id, view)
                    status["views"][view].update({"status": "failed", "openpose_status": "failed", "error": summary, "log": log_relative})
                    failures.append(summary)
                except Exception:
                    summary = f"{view.title()} analysis failed. See {log_relative}."
                    logger.exception("Unexpected OpenPose failure for session=%s view=%s", session_id, view)
                    status["views"][view].update({"status": "failed", "openpose_status": "failed", "error": summary, "log": log_relative})
                    failures.append(summary)
                self._save_status(session_dir, status, view=view)

            if not status["views"]:
                failures.append("No raw Side or Rear video was found.")
            status.update({
                "status": "failed" if failures else "complete",
                "stage": None,
                "completed_at": _timestamp(),
                "error": "; ".join(failures) if failures else None,
            })
            self._save_status(session_dir, status)
            with self._guard:
                self._jobs.discard(session_id)
        except Exception:
            logger.exception("Could not finalize OpenPose status for session=%s", session_id)
            status.update({
                "status": "failed",
                "stage": None,
                "completed_at": _timestamp(),
                "error": "Analysis could not be finalized. Check the station service log.",
            })
            try:
                self._save_status(session_dir, status)
                with self._guard:
                    self._jobs.discard(session_id)
            except OSError:
                logger.exception("Could not save failed OpenPose status for session=%s", session_id)
        finally:
            with self._guard:
                self._jobs.discard(session_id)

    def _run_view(
        self,
        session_dir: Path,
        view: str,
        log_path: Path,
        backend: str,
        wrapper_path: Path,
    ) -> dict[str, Any]:
        video_path = session_dir / "raw" / f"{view}.mp4"
        output_dir = session_dir / "openpose" / view
        json_dir = output_dir / "json"
        labeled_path = session_dir / "labeled-videos" / f"{view}_labeled.avi"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        command = [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(wrapper_path),
            "-Video",
            str(video_path),
            "-OutputDir",
            str(output_dir),
            "-LabeledVideoPath",
            str(labeled_path),
        ]
        with log_path.open("w", encoding="utf-8") as log_file:
            log_file.write(
                f"Started: {_timestamp()}\n"
                f"OpenPose backend: {backend}\n"
                f"Wrapper: {wrapper_path.name}\n"
                f"Input view: {view}\n"
                f"Command: {subprocess.list2cmdline(command)}\n\n"
            )
            log_file.flush()
            try:
                if not video_path.is_file():
                    raise RuntimeError(f"Input video is missing: {video_path}")
                if not wrapper_path.is_file():
                    raise RuntimeError(f"OpenPose wrapper not found: {wrapper_path}")
                json_dir.mkdir(parents=True, exist_ok=True)
                labeled_path.parent.mkdir(parents=True, exist_ok=True)
                completed = subprocess.run(
                    command,
                    cwd=REPO_ROOT,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    text=True,
                    check=False,
                )
            except (OSError, RuntimeError) as error:
                log_file.write(f"\nERROR: {error}\n")
                raise
            log_file.write(f"\nFinished: {_timestamp()}\nExit code: {completed.returncode}\n")
        if completed.returncode != 0:
            raise RuntimeError(f"OpenPose exited with code {completed.returncode}.")

        json_frame_count = sum(1 for _ in json_dir.glob("*_keypoints.json"))
        if json_frame_count == 0:
            raise RuntimeError("OpenPose completed without producing BODY_25 JSON frames.")
        if not labeled_path.is_file() or labeled_path.stat().st_size == 0:
            raise RuntimeError("OpenPose completed without producing the labeled video.")
        return {
            "json_frame_count": json_frame_count,
            "labeled_video": str(labeled_path.relative_to(session_dir)).replace("\\", "/"),
        }

    def mark_start_failed(self, session_id: str, summary: str) -> dict[str, Any]:
        try:
            session_dir = self._session_dir(session_id)
            with self._guard:
                status = self.get_status(session_id)
                status.update({
                    "status": "failed",
                    "stage": None,
                    "backend": os.environ.get("OPENPOSE_BACKEND", "cpu").strip().lower(),
                    "completed_at": _timestamp(),
                    "error": summary,
                })
                self._save_status(session_dir, status)
            return status
        except (OSError, OpenPoseRunnerError):
            logger.exception("Could not persist analysis launch failure for session=%s", session_id)
            return {
                "status": "failed",
                "started_at": None,
                "completed_at": _timestamp(),
                "error": summary,
                "views": {},
            }

    def retry_posture(self, session_id: str, view: str) -> dict[str, Any]:
        if view not in VIEWS:
            raise OpenPoseRunnerError(404, "View not found.")
        session_dir = self._session_dir(session_id)
        if not session_dir.is_dir():
            raise OpenPoseRunnerError(404, "Session not found.")
        json_dir = session_dir / "openpose" / view / "json"
        if not json_dir.is_dir() or not any(json_dir.glob("*_keypoints.json")):
            raise OpenPoseRunnerError(409, f"No OpenPose BODY_25 JSON frames found for {view}.")
        with self._guard:
            if session_id in self._jobs:
                raise OpenPoseRunnerError(409, "Analysis is already processing for this session.")
            status = self.get_status(session_id)
            view_status = status.setdefault("views", {}).setdefault(view, {})
            for key in ("analysis_dir", "summary", "plots"):
                view_status.pop(key, None)
            view_status.update({
                "status": "processing", "openpose_status": "complete",
                "posture_status": "processing", "json_frame_count": sum(1 for _ in json_dir.glob("*_keypoints.json")),
                "error": None,
            })
            labeled = session_dir / "labeled-videos" / f"{view}_labeled.avi"
            if labeled.is_file() and labeled.stat().st_size:
                view_status["labeled_video"] = f"labeled-videos/{view}_labeled.avi"
            status.update({"status": "processing", "stage": "posture_analysis", "completed_at": None, "error": None})
            self._persist_status(session_dir, status, view=view, replace_view=True)
            self._jobs.add(session_id)
            worker = threading.Thread(
                target=self._retry_posture_worker,
                args=(session_id, session_dir, view, status),
                name=f"posture-{session_id}-{view}",
                daemon=True,
            )
            try:
                worker.start()
            except RuntimeError as error:
                self._jobs.discard(session_id)
                view_status.update({"status": "failed", "posture_status": "failed", "error": str(error)})
                status.update({"status": "failed", "stage": None, "error": str(error)})
                self._persist_status(session_dir, status, view=view)
                raise OpenPoseRunnerError(500, "Could not start posture analysis worker.") from error
            return status

    def _retry_posture_worker(
        self, session_id: str, session_dir: Path, view: str, status: dict[str, Any]
    ) -> None:
        try:
            result = run_posture_analysis(session_dir, view)
            status["views"][view].update(result)
            status["views"][view].update({"status": "complete", "posture_status": "complete", "error": None})
        except Exception as error:
            logger.exception("Posture retry failed for session=%s view=%s", session_id, view)
            status["views"][view].update({
                "status": "failed", "posture_status": "failed", "error": f"{view.title()} posture analysis failed: {error}",
            })
        finally:
            views = status["views"].values()
            failed = [item.get("error") for item in views if item.get("status") == "failed"]
            complete = bool(status["views"]) and all(item.get("status") == "complete" for item in views)
            status.update({
                "status": "complete" if complete else "failed" if failed else "pending",
                "stage": None,
                "completed_at": _timestamp(),
                "error": "; ".join(item for item in failed if item) or None,
            })
            try:
                self._save_status(session_dir, status, view=view)
            except (OSError, json.JSONDecodeError, InvalidAnalysisStatusError):
                logger.exception("Could not persist final posture status for session=%s view=%s", session_id, view)
            finally:
                with self._guard:
                    self._jobs.discard(session_id)

    def _save_status(
        self,
        session_dir: Path,
        status: dict[str, Any],
        *,
        view: str | None = None,
        replace: bool = False,
        replace_view: bool = False,
    ) -> None:
        status_path = session_dir / "analysis_status.json"
        if replace:
            write_status(status_path, status)
            _notify_status_listeners(session_dir.name)
            return

        def apply_update(current: dict[str, Any]) -> None:
            for key, value in status.items():
                if key != "views":
                    current[key] = value
            if view is None:
                return
            view_status = status.get("views", {}).get(view)
            if view_status is None:
                return
            current_views = current.setdefault("views", {})
            if replace_view:
                current_views[view] = dict(view_status)
            else:
                current_views.setdefault(view, {}).update(view_status)

        update_status(status_path, apply_update, views=VIEWS)
        _notify_status_listeners(session_dir.name)

    def _persist_status(
        self,
        session_dir: Path,
        status: dict[str, Any],
        *,
        view: str | None = None,
        replace: bool = False,
        replace_view: bool = False,
    ) -> None:
        try:
            self._save_status(
                session_dir,
                status,
                view=view,
                replace=replace,
                replace_view=replace_view,
            )
        except OSError as error:
            logger.exception("Could not persist analysis status for session=%s", session_dir.name)
            raise OpenPoseRunnerError(
                500,
                "Could not save analysis status. Check the station service log.",
            ) from error

    @staticmethod
    def _session_dir(session_id: str) -> Path:
        if not session_id or Path(session_id).name != session_id or session_id in {".", ".."}:
            raise OpenPoseRunnerError(400, "Invalid session ID.")
        session_dir = (SESSIONS_DIR / session_id).resolve()
        if session_dir.parent != SESSIONS_DIR.resolve():
            raise OpenPoseRunnerError(400, "Invalid session ID.")
        return session_dir


openpose_runner = OpenPoseRunner()
