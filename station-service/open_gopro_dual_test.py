"""Standalone HERO13 USB/NCM bench test. Run python -m open_gopro_dual_test --help."""

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import cv2


from gopro_usb import discover, start_camera


def observe(receivers, seconds, preview):
    """Require fresh decoded frames in every one-second interval, including after a stop."""
    start = time.monotonic()
    counts = {s: r.snapshot()[0] for s, r in receivers.items()}
    previous = counts.copy()
    next_check = start + 1
    while True:
        for serial, receiver in receivers.items():
            if receiver.failure:
                raise RuntimeError(f"{serial}: {receiver.failure}")
            if preview:
                _, frame = receiver.snapshot()
                if frame is not None:
                    cv2.imshow(serial, frame)
        if preview:
            cv2.waitKey(1)
        time.sleep(0.03)
        now = time.monotonic()
        if now >= next_check:
            current = {s: r.snapshot()[0] for s, r in receivers.items()}
            for serial in current:
                if current[serial] <= previous[serial]:
                    raise RuntimeError(f"{serial}: stream stalled during observation")
            if now - start >= seconds:
                return {s: current[s] - counts[s] for s in current}
            previous = current
            next_check = now + 1


def save_frame(directory, serial, cam, frame):
    labeled = frame.copy()
    label = f"{serial}   {cam.adapter}   {cam.ip}"
    cv2.rectangle(labeled, (0, 0), (labeled.shape[1], 31), (0, 0, 0), -1)
    cv2.putText(labeled, label, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
    if not cv2.imwrite(str(directory / f"{serial}.jpg"), labeled):
        raise OSError(f"Could not save frame for {serial}")


def run(args):
    cameras = {}
    metadata = {}
    for cam in discover():
        info = cam.identity()
        serial = info["serial_number"]
        state = cam.get("camera/state")["status"]
        print(f"{serial} | {info['model_name']} | firmware {info['firmware_version']} | "
              f"{cam.adapter} ifIndex {cam.index} MAC {cam.mac} | {cam.host} -> {cam.ip} | "
              f"encoding={state['10']} Webcam={cam.status()}", flush=True)
        if serial in cameras:
            raise ValueError(f"Both interfaces returned {serial}")
        cameras[serial] = cam
        metadata[serial] = {**vars(cam), **info}
    if len(cameras) != 2:
        raise RuntimeError(f"Expected two independently identified HERO13s, found {len(cameras)}")
    if args.discover_only:
        return
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is required on PATH")
    a, b = sorted(cameras)  # Test roles only; all lookups and evidence use the full serial.
    if args.output:
        directory = args.output.resolve() / datetime.now(timezone.utc).strftime("gopro-dual-%Y%m%dT%H%M%S.%fZ")
        directory.mkdir(parents=True)
    else:
        directory = Path(tempfile.mkdtemp(prefix="gopro-dual-"))
    print(f"Evidence: {directory}", flush=True)
    report = {"utc": datetime.now(timezone.utc).isoformat(), "cameras": metadata, "passed": False}
    try:
        for serial, cam in cameras.items():
            if cam.get("camera/state")["status"]["10"]:
                raise RuntimeError(f"{serial}: camera is recording")
            if cam.status() in (2, 3):
                if serial != args.release_active:
                    raise RuntimeError(f"{serial}: active Webcam feed; release it before testing")
                cam.idle()
        for serial, port in ((a, args.port), (b, args.port + 1)):
            metadata[serial]["udp_destination"] = f"udp://{cameras[serial].host}:{port}"
        with ExitStack() as cleanup:
            if args.preview:
                cleanup.callback(cv2.destroyAllWindows)
                for offset, serial in enumerate((a, b)):
                    cv2.namedWindow(serial)
                    cv2.moveWindow(serial, offset * 650, 60)
            first = cleanup.enter_context(ExitStack())
            ra = start_camera(first, cameras[a], a, args.port, ffmpeg, directory)
            rb = start_camera(cleanup, cameras[b], b, args.port + 1, ffmpeg, directory)
            both = {a: ra, b: rb}
            report["concurrent_frames"] = observe(both, 5, args.preview)
            fa, fb = ra.snapshot()[1], rb.snapshot()[1]
            for serial, frame in ((a, fa), (b, fb)):
                save_frame(directory, serial, cameras[serial], frame)
            # Compare scene content before applying source labels; downsampling suppresses codec noise.
            difference = cv2.absdiff(cv2.resize(fa, (32, 18), interpolation=cv2.INTER_AREA),
                                     cv2.resize(fb, (32, 18), interpolation=cv2.INTER_AREA))
            report["scene_mean_absolute_difference_0_to_255"] = round(float(difference.mean()), 2)
            first.close()
            if args.preview:
                cv2.destroyWindow(a)
            stopped_states = {s: c.status() for s, c in cameras.items()}
            report["webcam_status_while_A_stopped"] = stopped_states
            if stopped_states[a] not in (0, 1) or stopped_states[b] != 2:
                raise RuntimeError("Camera states failed the independent-stop check")
            report["frames_while_A_stopped"] = observe({b: rb}, 5, args.preview)
            ra = start_camera(cleanup, cameras[a], a, args.port, ffmpeg, directory)
            report["serials_after_A_restart"] = {}
            for serial, cam in cameras.items():
                returned = cam.identity()["serial_number"]
                report["serials_after_A_restart"][cam.ip] = returned
                if returned != serial:
                    raise RuntimeError(f"{cam.ip}: camera identity changed")
            report["frames_after_A_restart"] = observe({a: ra, b: rb}, 5, args.preview)
            report["B_max_decoded_frame_gap_seconds"] = round(rb.max_gap, 3)
            if rb.max_gap > 1:
                raise RuntimeError("Camera B stalled for over a second during the test")
            if report["scene_mean_absolute_difference_0_to_255"] < 2:
                raise RuntimeError("Scenes visually inconclusive. Point cameras at distinct subjects and rerun.")
        report["final_webcam_status"] = {s: c.status() for s, c in cameras.items()}
        if any(status not in (0, 1) for status in report["final_webcam_status"].values()):
            raise RuntimeError("A camera still reports active after release")
        report["passed"] = True
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        (directory / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--discover-only", action="store_true", help="query both identities and states, then exit")
    parser.add_argument("--preview", action="store_true", help="show both feeds during observation")
    parser.add_argument("--port", type=int, default=18554, help="first of two adjacent UDP destination ports")
    parser.add_argument("--output", type=Path, help="parent for a new evidence directory (default: system temp)")
    parser.add_argument("--release-active", metavar="SERIAL", help="release an existing Webcam feed on this serial")
    args = parser.parse_args()
    if not 1 <= args.port < 65535:
        parser.error("--port must be 1 through 65534")
    try:
        run(args)
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError, http.client.HTTPException) as exc:
        sys.exit(f"Bench test failed: {exc}")
