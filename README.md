# Ophthalmology resident ergonomics training station

On a configured Windows workstation, run `.\start-station.cmd` from the repository root to launch the station backend and React frontend, then open [the station interface](http://127.0.0.1:5173).

## Project overview

A resident records a practice session from Side and Rear cameras. OpenPose BODY_25 supplies the landmarks used to measure neck, trunk and shoulder posture. The station reports time in each Reference Zone and selected RULA-derived categories for training feedback. The desktop supports recording and review. The mobile app reviews results for the signed-in account. Clinical diagnosis and a complete RULA grand score are outside the system’s scope.

## System architecture

| Component | Responsibility |
| --- | --- |
| [Station service](station-service/README.md) | Windows FastAPI process owns camera handles, recording, accounts, authorization, analysis jobs and frame retrieval. |
| [Desktop](resident-interface/README.md) | React/Vite client subscribes to previews, controls sessions and inspects results. |
| [OpenPose runtime](openpose-pipeline/README.md) | PowerShell wrappers run native Windows CPU or WSL2/NVIDIA inference. Install binaries and BODY_25 weights separately. |
| Session storage | `station-service/sessions/<session_id>/` holds ownership metadata, videos, timestamps, landmarks, metrics and job logs. Local account data defaults to `station-service/auth.sqlite3`. |
| [Mobile](resident-mobile/README.md) | Expo/React Native client calls the same authorized history and analysis APIs over HTTPS. |

The three `anipose-pipeline-v*` directories, root Python requirements and baseline-model helper belong to earlier experiments. Install the station’s own requirements for the current system.

## Resident and admin workflows

1. Sign in, open **Cameras**, rescan if needed, assign distinct Side and Rear devices, and save the configuration.
2. Practice on **Neutral Posture** with the live preview and optional calibration guide.
3. Open **New Session**, enter a label and start. Hold your neutral position for the **first 10 seconds of recording**, then perform the practice task.
4. Stop the session. The station saves the recordings and automatically runs OpenPose and posture analysis per view.
5. Open **Session Analysis**. Review Reference Zone exposure and tracking coverage, select a posture, inspect the RULA-derived categories, and click a time-series point. Switch cameras to see the nearest recorded moment from the other view.

Residents see their own sessions. Admins see all sessions, including unassigned legacy recordings, and use **Invite Users** on Home to send a single-use registration link.

## Quick start

Use Windows PowerShell, Python with venv, and Node.js with npm (22.13 or newer for mobile). Start each block in a fresh terminal at the repository root.

**Backend.** On a new checkout, install dependencies and migrate the identity database. Bootstrap the first administrator once per development database.

```powershell
cd station-service
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m alembic upgrade head
python -m auth.create_admin
$env:AUTH_ALLOW_INSECURE_LOCAL_HTTP = "1"
$env:OPENPOSE_BACKEND = "cpu"
python -m uvicorn app:app --reload --host 127.0.0.1 --port 8000
```

Choose `wsl` for the configured NVIDIA workstation. A directly started backend defaults to CPU. Follow the [OpenPose build and smoke test](openpose-pipeline/README.md) before making a recording for analysis.

**Desktop.**

```powershell
cd resident-interface
npm.cmd ci
npm.cmd run dev -- --host 127.0.0.1
```

Open [the desktop station](http://127.0.0.1:5173). On subsequent runs, [start-station.cmd](start-station.cmd) starts both servers in separate windows. The launcher defaults to WSL and honors an existing `OPENPOSE_BACKEND` selection. Press Ctrl+C in each console to stop.

**Mobile review.** Configure a trusted HTTPS station API reachable from the device. The desktop launcher binds to loopback. Follow the [physical-device networking guide](resident-mobile/README.md).

```powershell
cd resident-mobile
npm.cmd ci
if (-not (Test-Path .env.local)) { Copy-Item .env.example .env.local }
notepad .env.local
# Set EXPO_PUBLIC_API_BASE_URL to your reachable HTTPS API, save, then start Metro.
npm.cmd start -- --lan
```

## Current status and remaining work

The station supports persistent camera assignments, live calibration guides, neutral preparation, recording, automatic processing, four posture measures, Reference Zone exposure, detailed categories and synchronized two-view inspection. Invite-only accounts and server-side ownership checks cover desktop and mobile review. Mobile supports sign-in, session history, charts and selected-point details.

Multi-station use still needs a centralized identity database, session catalog and analysis API. Remote image review needs authorized media storage and synchronization; raw video currently stays on the recording station. Production HTTPS, institutional access and retention arrangements, signed mobile distribution and device acceptance testing remain deployment work.

## Handoff checklist

- [ ] Clone the repository and read this guide. Install backend dependencies, migrate the database and bootstrap a development admin.
- [ ] Configure an OpenPose backend and run its short-video smoke test.
- [ ] Start FastAPI and Vite, sign in, assign the station cameras and check both previews.
- [ ] Run the [backend tests](station-service/README.md#tests), [desktop build](resident-interface/README.md#run-and-build) and [mobile checks](resident-mobile/README.md#verification).
- [ ] Record a short two-camera session with a neutral opening. Verify analysis completes, chart points load frames, and switching views preserves chart time.
- [ ] Follow the [demo flow](DEMO.md). Before organization transfer, confirm sharing clearance for historical camera snapshots and experiment outputs.
