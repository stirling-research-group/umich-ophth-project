"""Real lab acceptance check for one newly recorded session (desktop + mobile API).

Run on the lab workstation while the station API is running, after Resident A has
recorded a session through the desktop interface and analysis has finished:

    python lab_acceptance.py --api http://127.0.0.1:8000 --origin http://127.0.0.1:5173

Passwords are prompted without echo and nothing secret is printed. Run it again after
restarting FastAPI with --restart-check to confirm persistence.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from getpass import getpass
from pathlib import Path

import cv2
import httpx

SERVICE_DIR = Path(__file__).resolve().parent
METRICS = ("neck_flexion_extension", "forward_trunk_lean", "lateral_trunk_lean", "shoulder_hiking")
MEDIA_FIELDS = {"review_media_views", "review_media_available"}
results: list[tuple[str, bool, str]] = []


def record(name: str, passed: bool, detail: str = "") -> bool:
    results.append((name, passed, detail))
    print(f"[{'PASS' if passed else 'FAIL'}] {name}{': ' + detail if detail else ''}")
    return passed


def without_media(value: dict) -> dict:
    return {key: item for key, item in value.items() if key not in MEDIA_FIELDS}


class Station:
    def __init__(self, api: str, origin: str) -> None:
        self.api, self.origin = api.rstrip("/"), origin

    def desktop(self, email: str, password: str) -> httpx.Client:
        client = httpx.Client(base_url=self.api, headers={"Origin": self.origin}, timeout=60)
        response = client.post("/auth/login", json={"email": email, "password": password})
        if response.status_code != 204:
            sys.exit(f"Desktop login failed for {email}: HTTP {response.status_code} {response.text}")
        return client

    def mobile(self, email: str, password: str) -> httpx.Client:
        client = httpx.Client(base_url=self.api, timeout=60)
        response = client.post("/auth/token", json={"email": email, "password": password})
        if response.status_code != 200:
            sys.exit(f"Mobile token login failed for {email}: HTTP {response.status_code} {response.text}")
        client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
        return client


def account(role: str) -> tuple[str, str]:
    email = input(f"{role} email: ").strip()
    return email, getpass(f"{role} password (hidden): ")


def check_files(session_dir: Path, metadata: dict) -> None:
    for view in ("side", "rear"):
        capture = cv2.VideoCapture(str(session_dir / "raw" / f"{view}.mp4"))
        readable, frame = capture.read()
        frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        capture.release()
        record(f"{view.title()} MP4 readable", bool(readable and frame is not None), f"{frames} frames")
        with (session_dir / "raw" / f"{view}_timestamps.csv").open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        times = [float(row["seconds_from_session_start"]) for row in rows]
        indices = [int(row["frame_index"]) for row in rows]
        expected = (metadata.get("frame_counts") or {}).get(view)
        record(f"{view.title()} timestamps valid",
               bool(rows) and indices == list(range(len(rows))) and all(b >= a for a, b in zip(times, times[1:]))
               and (expected is None or expected == len(rows)),
               f"{len(rows)} rows, 0.000–{times[-1]:.3f}s" if times else "empty")
        json_count = len(list((session_dir / "openpose" / view / "json").glob("*.json")))
        record(f"{view.title()} OpenPose JSON generated", json_count > 0, f"{json_count} files")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--origin", default="http://127.0.0.1:5173", help="AUTH_WEB_ORIGIN of the desktop interface")
    parser.add_argument("--session", help="Session ID (default: Resident A's newest session)")
    parser.add_argument("--restart-check", action="store_true", help="Only re-check login, catalog and ownership")
    args = parser.parse_args()
    station = Station(args.api, args.origin)

    a_email, a_password = account("Resident A (recorded the session)")
    b_email, b_password = account("Resident B (must NOT see it)")
    admin_email, admin_password = account("Administrator")
    a_desktop, a_mobile = station.desktop(a_email, a_password), station.mobile(a_email, a_password)
    a_me_desktop, a_me_mobile = a_desktop.get("/auth/me").json(), a_mobile.get("/auth/me").json()
    record("Same user ID on desktop and mobile", a_me_desktop == a_me_mobile and a_me_desktop["role"] == "resident",
           f"{a_me_mobile['id']} {a_me_mobile['email']} {a_me_mobile['role']}")
    a_id = a_me_mobile["id"]

    mobile_rows = a_mobile.get("/sessions").json()["sessions"]
    session_id = args.session or (mobile_rows[0]["session_id"] if mobile_rows else None)
    if session_id is None:
        sys.exit("Resident A has no sessions. Record one through the desktop interface first.")
    print(f"Session ID: {session_id}")
    mobile_row = next((row for row in mobile_rows if row["session_id"] == session_id), None)
    record("Mobile sees the session", mobile_row is not None)
    record("Catalog owner is Resident A", bool(mobile_row) and mobile_row["owner_user_id"] == a_id)

    session_dir = SERVICE_DIR / "sessions" / session_id
    metadata = json.loads((session_dir / "metadata.json").read_text(encoding="utf-8")) if session_dir.is_dir() else {}
    # The recorder names the folder after the authenticated owner when recording starts.
    record("Owner set automatically at recording start",
           session_id.startswith(f"{a_id}_") and metadata.get("owner_user_id") == a_id,
           f"folder prefix and metadata.json owner = {metadata.get('owner_user_id')}")

    admin_mobile = station.mobile(admin_email, admin_password)
    admin_rows = {row["session_id"]: row for row in admin_mobile.get("/sessions").json()["sessions"]}
    record("Admin sees the session", session_id in admin_rows and admin_rows[session_id].get("owner_email") == a_email)
    if args.restart_check:
        record("Session still cataloged after restart", mobile_row is not None and session_id in admin_rows)
        return summary()

    check_files(session_dir, metadata)
    desktop_detail = a_desktop.get(f"/sessions/{session_id}").json()
    mobile_detail = a_mobile.get(f"/sessions/{session_id}").json()
    record("Analysis complete", mobile_detail["analysis_status"]["status"] == "complete",
           json.dumps({view: (item.get("openpose_status"), item.get("posture_status"))
                       for view, item in mobile_detail["analysis_status"].get("views", {}).items()}))
    summaries = mobile_detail.get("posture_summaries", [])
    record("All four posture summaries available",
           sorted(item["metric"] for item in summaries if item["status"] == "available") == sorted(METRICS),
           ", ".join(f"{item['metric']}={item['status']}" for item in summaries))
    record("Session detail identical on desktop and mobile", without_media(desktop_detail) == without_media(mobile_detail))
    desktop_row = next(row for row in a_desktop.get("/sessions").json()["sessions"] if row["session_id"] == session_id)
    record("Session row identical on desktop and mobile", without_media(desktop_row) == without_media(mobile_row))
    record("Mobile review media reported unavailable", mobile_detail["review_media_available"] is False)

    print(f"\n{'metric':24} {'within %':>9} {'outside %':>10} {'assessed %':>11}  categories")
    for item in summaries:
        zone = item["reference_zone_exposure"]
        categories = "; ".join(f"{c['label']} {c['percent_of_valid_time']}" for c in item["category_distribution"])
        print(f"{item['metric']:24} {zone['within_percent']!s:>9} {zone['outside_percent']!s:>10} "
              f"{item['valid_tracking_percent']!s:>11}  {categories}")
    print()
    for metric in METRICS:
        desktop_series = a_desktop.get(f"/sessions/{session_id}/analysis/metrics/{metric}")
        mobile_series = a_mobile.get(f"/sessions/{session_id}/analysis/metrics/{metric}")
        points = mobile_series.json().get("points", []) if mobile_series.status_code == 200 else []
        record(f"Time series identical: {metric}",
               desktop_series.status_code == mobile_series.status_code == 200 and desktop_series.json() == mobile_series.json(),
               f"{len(points)} points")

    middle = (metadata.get("duration_seconds") or 0) / 2
    for view in ("side", "rear"):
        frame = a_desktop.get(f"/sessions/{session_id}/analysis/frame", params={"view": view, "time_seconds": middle})
        record(f"Desktop {view} frame at {middle:.2f}s", frame.status_code == 200 and frame.headers.get("content-type") == "image/jpeg",
               f"HTTP {frame.status_code}")

    b_desktop, b_mobile = station.desktop(b_email, b_password), station.mobile(b_email, b_password)
    b_ids = [row["session_id"] for row in b_mobile.get("/sessions").json()["sessions"]]
    record("Resident B cannot list it", session_id not in b_ids)
    for label, client, path in (
        ("detail", b_mobile, f"/sessions/{session_id}"),
        ("time series", b_mobile, f"/sessions/{session_id}/analysis/metrics/neck_flexion_extension"),
        ("frame (desktop)", b_desktop, f"/sessions/{session_id}/analysis/frame?view=side&frame=0"),
        ("frame (mobile)", b_mobile, f"/sessions/{session_id}/analysis/frame?view=side&frame=0"),
    ):
        status = client.get(path).status_code
        record(f"Resident B denied {label}", status == 404, f"HTTP {status}")
    record("Admin opens the session", admin_mobile.get(f"/sessions/{session_id}").status_code == 200)
    summary()


def summary() -> None:
    failed = [name for name, passed, _ in results if not passed]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed.")
    if failed:
        print("Failed: " + "; ".join(failed))
        sys.exit(1)


if __name__ == "__main__":
    main()
