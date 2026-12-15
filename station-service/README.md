# Station Service

The local FastAPI backend handles camera discovery and assignment, persistent camera streams, session recording and metadata, OpenPose orchestration, posture analysis, and session APIs. It does not expose cameras directly to React; the service owns camera access.

## Setup and start

Run from PowerShell in `station-service/`:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m alembic upgrade head
python -m auth.create_admin
$env:AUTH_ALLOW_INSECURE_LOCAL_HTTP = "1"
$env:OPENPOSE_BACKEND = "cpu" # Or "wsl" on an NVIDIA/WSL workstation.
python -m uvicorn app:app --reload --host 127.0.0.1 --port 8000
```

After this first setup, [start-station.cmd](../start-station.cmd) at the repository root starts this backend, the desktop interface and, when its certificate exists, the [mobile HTTPS gateway](#mobile-https-gateway). The launcher sets `AUTH_ALLOW_INSECURE_LOCAL_HTTP=1` and defaults `OPENPOSE_BACKEND` to `wsl` unless you have already set it.

Run `python -m auth.create_admin` once after migrating. It prompts for an email and a password of 12–128 characters with echo disabled. It refuses, without changing anything, if the database already has an administrator or an account for that email. Later account creation uses invitations. Apply `python -m alembic upgrade head` when upgrading the database schema.

Run `python -m auth.list_users` to see which identity database this machine uses and the accounts it holds (user ID, email, role, active/inactive, creation time). It never prints password hashes or tokens.

## Development databases

- Uvicorn, `auth.create_admin`, `auth.list_users`, invitations, Alembic, and tests all read one setting from `auth/config.py`. With `AUTH_DATABASE_URL` unset, that is `station-service/auth.sqlite3`, resolved from the code location, so the working directory does not matter. A relative SQLite path in `AUTH_DATABASE_URL` also resolves against `station-service/`.
- Local SQLite accounts are machine-specific. Creating an admin on Computer A does not create that user on Computer B. Login on B returns the generic `401 Invalid email or password.`
- Each development machine needs its own bootstrap admin: `python -m alembic upgrade head`, then `python -m auth.create_admin`. Reusing the same email is fine; it is a separate record with its own password hash.
- Never synchronize or commit credential databases through Git, OneDrive, or a network share. `auth.sqlite3*` is Git-ignored.
- The desktop and a phone that use the same station share its accounts and sessions. The phone reaches this backend through the mobile HTTPS gateway. Production and multiple stations need one centralized API backed by one server database (for example, PostgreSQL through `AUTH_DATABASE_URL`) so every workstation authenticates against the same accounts.

The backend defaults to `cpu` when `OPENPOSE_BACKEND` is unset. Set `$env:OPENPOSE_BACKEND = "wsl"` for NVIDIA/WSL. The authenticated station interface can check readiness at `GET /openpose/status`. See [OpenPose setup](../openpose-pipeline/README.md) for installing either runtime.

The React interface runs separately from `resident-interface/` with `npm.cmd run dev -- --host 127.0.0.1`. Use `http://127.0.0.1:5173` for the default browser origin.

## Configuration

| Variable | Purpose |
| --- | --- |
| `OPENPOSE_BACKEND` | `cpu` (the default when the backend is started directly) or `wsl`. With any other value, `GET /openpose/status` reports `not_configured` with an error and analysis refuses to start. |
| `STATION_ID` | Optional label stored with each newly cataloged session and returned as `station_id`, to identify the recording workstation. |
| `AUTH_DATABASE_URL` | SQLAlchemy database URL for identity data and the session catalog (one database). Omit it to use the Git-ignored `station-service/auth.sqlite3`. For PostgreSQL install `psycopg[binary]`, set a `postgresql+psycopg://` URL in the environment, and run the same Alembic migrations. Keep database credentials out of Git and preserve user IDs when migrating data. |
| `AUTH_WEB_ORIGIN` | Trusted web origin for credentialed CORS, browser writes, and generated invitation links. Defaults to `http://127.0.0.1:5173`. Set it to the actual HTTPS frontend origin for a deployed station, or include the new port if you change the local Vite port. |
| `AUTH_ALLOW_INSECURE_LOCAL_HTTP` | Use `1` for local HTTP development on loopback. The backend accepts `127.0.0.1`, `localhost`, and `[::1]` on the configured frontend port in this mode. Leave it unset for deployment. |

Deploy the web app and API over HTTPS on the same site. Browser login sets a host-only, HttpOnly, SameSite=Strict cookie that expires after eight hours. HTTPS cookies have the `Secure` flag and a `__Host-` prefix. Browser mutations require the configured origin. The database stores hashes of random authentication and invitation tokens, so there is no application signing secret. Passwords use Argon2id. Login attempts are limited in memory to 12 per source IP per one-minute window. Further attempts return `429` with `Retry-After`. Requests through the mobile gateway count against the phone's IP, which the gateway forwards from loopback. A multi-worker deployment should use a shared limit at its gateway.

## Accounts and session ownership

- Log in with email and password. `GET /auth/me` returns ID, email, and role. Logging out revokes the current credential on the server.
- As an administrator, open **Invite Users** on Home, enter the resident's email, and copy the generated link to share privately. The link expires in 24 hours. The resident opens it, confirms the supplied email, sets a password, and logs in. There is no public signup form. An active account or a pending invitation for the same address returns a conflict.
- Start a New Session while logged in to create an owned recording. The server records the logged-in user's ID as `owner_user_id` in the `station_sessions` catalog table, and also in `metadata.json` as a backup copy. The catalog is canonical: authorization never reads the owner from the session label, a typed name, or an edited file once the session is cataloged. Residents can list, open, and review only their own sessions, on desktop and mobile. Administrators see all sessions and the owner's email when available.
- The catalog stores ownership, label, recording and analysis status, Side/Rear availability, and times. Videos, CSVs, and analysis outputs stay in `sessions/<session_id>/`. The catalog is updated at start, stop, and analysis-status changes. On every service start, and whenever the session list is requested, the service backfills session directories that have no catalog row. If the database is briefly unavailable during a recording, the recording continues and its owner is recovered from `metadata.json` later.
- Legacy directories with no owner, or with an owner ID that is not an account, are cataloged as unassigned. They appear as **Unassigned** for administrators and are hidden from residents. An administrator can assign one once with `PUT /admin/sessions/{session_id}/owner` and JSON `{"owner_user_id": "<user ID>"}`. Find user IDs with `python -m auth.list_users`. Sessions that already have an owner return `409`.
- To verify isolation, create two residents, record and save one session as each, and copy Resident B's Session Analysis URL while logged in as B. Log in as A in a separate browser profile. The list contains A's session and the direct URL for B's session returns `404` from the API. An administrator can open both.

## Important files

| Path | Responsibility |
| --- | --- |
| `app.py` | FastAPI routes and service lifecycle. |
| `cameras.py`, `station_cameras.py` | Camera preview and the shared physical capture streams. |
| `gopro_usb.py` | HERO13 discovery over GoPro NCM adapters, serial verification, Open GoPro control and per-camera UDP/FFmpeg decoding. |
| `camera_diagnostics.py`, `open_gopro_dual_test.py` | Camera inventory diagnostic and the standalone two-GoPro bench test (see below). |
| `camera_config.py` | Persisted Side and Rear camera assignments. |
| `session_manager.py`, `recording.py` | Recording lifecycle, video files, timestamps, and metadata. |
| `openpose_runner.py` | Starts CPU/WSL inference, tracks per-view stages, and supports posture-only retries. |
| `posture_analysis_runner.py` | Runs posture analysis from existing OpenPose JSON and checks expected outputs. |
| `analysis_status_store.py` | Reads and synchronizes atomic per-session status-file updates. |
| `session_access.py`, `session_catalog.py`, `session_analysis_data.py` | Ownership checks, the database session catalog and its reconciliation, session details, and analysis data served to clients. |
| `auth/`, `migrations/` | Database-backed identity, invitations, authentication sessions, and the session catalog model. |
| `mobile_gateway.py` | Development-only HTTPS gateway on port 8443 that forwards the mobile app's routes to this backend. |
| `demo_session.py` | Creates or removes a synthetic Session Analysis recording for UI work ([desktop guide](../resident-interface/README.md#develop-with-a-demo-session-analysis-recording)). |
| `lab_acceptance.py` | Lab acceptance check of one real recorded session across the desktop and mobile APIs. |
| `analysis/` | BODY_25 JSON loading, posture metrics, and CSV/summary/plot generation. |
| `sessions/` | Runtime session data; ignored by Git. |
| `requirements.txt` | FastAPI, Uvicorn, OpenCV, and backend dependencies. |
| `test_*.py` | Backend regression and unit tests. |

## Cameras and lab troubleshooting

In **Cameras**, rescan after connecting devices, assign distinct Side and Rear devices, then save. The manager uses stable device IDs; reassign old numeric indices in this screen. Preview and recording subscribe to station-owned streams. Leaving a preview releases its subscription while configured cameras stay open.

| Source | Identity saved for each role | How frames reach the station |
| --- | --- | --- |
| Brio and other Windows webcams | `dshow:<hash>` | OpenCV opens the enumerated DirectShow device |
| HERO13 Black over USB | `gopro-usb:<full camera serial>` | Source-bound Open GoPro HTTP control, UDP MPEG-TS and one FFmpeg decoder per camera |

For direct HERO13 capture, install FFmpeg on the backend process's PATH and connect each powered camera over its own active GoPro NCM interface. The station verifies the full serial returned by the camera before starting its feed. It requests a separate UDP receiver on each host interface (first available station port in 18554–18809) and accepts packets only from the paired camera's IP. The decoder currently supplies 640 × 360 BGR frames at nominally 30 FPS, matching the tested bench format. Preview clients and MP4 recorders subscribe to that same capture. USB streams work without the GoPro Webcam desktop utility. Close competing feeds if the camera reports it is in use, then rescan.

**Existing assignments.** Ordinary DirectShow assignments retain their IDs. The former GoPro virtual webcam identifies a software filter and has no physical serial. Select the intended serial for each affected role once and save. The station suppresses that specific filter when it discovers a verified direct HERO13. Adapter numbering, MAC and host address are discovery metadata. Reconnect a camera and rescan to restore its saved role by serial.

If an NCM link drops midstream, the camera can keep sending after Windows restores the link. On rescan, the running backend can resume its interrupted feed by verifying the full serial and decoding fresh packets from its previous sender IP and port at the original host IP and port. An unfamiliar active feed produces a contention error. After a backend crash, release a lingering Webcam feed before rescanning. Normal shutdown stops the configured streams, closes their UDP ports and exits their decoders.

From the station-service virtual environment, run `python -m camera_diagnostics` to list every UsbNcm adapter and profile, every DirectShow capture entry in enumeration order, and the saved camera roles. The CLI runs fresh discovery without opening streams. To compare Windows with the running station's cached inventory and stream states, open `GET /cameras/diagnostics` on the backend in a signed-in station browser. Either diagnostic can run while recording. For an independent DirectShow listing, run `ffmpeg -hide_banner -list_devices true -f dshow -i dummy` if FFmpeg is installed. Its alternative names identify DirectShow monikers. The diagnostic reads the actual `DevicePath` property separately.

The station hashes the case-folded DirectShow `DevicePath`, falling back to the moniker display name when a virtual camera omits the path. A software moniker identifies the virtual filter. The camera supplying frames to that filter can change while the station ID stays the same. Identically named filters with distinct IDs can be assigned independently.

### Lab workstation findings

Windows Plug and Play identified two HERO13 Black cameras. With GoPro Webcam 1.2.2.867 running, UsbNcm interface 19 was Up/Public and interface 11 was Disconnected with no active profile. FFmpeg, the DirectShow property bags and station enumeration agreed on this video-input inventory.

| Index | FriendlyName | DevicePath | Software moniker when DevicePath is absent |
| --- | --- | --- | --- |
| 0 | Brio 101 | `\\?\usb#vid_046d&pid_094d&mi_00#7&999d3e9&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global` | |
| 1 | AMD Privacy View camera | Absent | `@device:sw:{860BB310-5D01-11D0-BD3B-00A0C911CE86}\{99621C9D-7C66-4B70-86D1-E0CE7A8D7463}` |
| 2 | OBS Virtual Camera | Absent | `@device:sw:{860BB310-5D01-11D0-BD3B-00A0C911CE86}\{A3FCE0F5-3493-419F-958A-ABA1250EC20B}` |
| 3 | GoPro Webcam | Absent | `@device:sw:{860BB310-5D01-11D0-BD3B-00A0C911CE86}\{FDB60968-EC75-4CF9-BC63-7A2C7FFBF210}` |

The lab subsequently confirmed that with both links Up, Windows still exposed one GoPro virtual camera and the station discovered one GoPro. The direct USB bench test below addresses both physical cameras separately.

### USB network profiles

Check every adapter in the diagnostic. At inspection the Public profile had a default inbound action of Block, with inbound exceptions and local firewall rules enabled. The active policy store contained an enabled inbound GoPro Webcam allow rule on both Private and Public. Policy can differ between lab deployments. Only where institutional IT permits Private classification for the GoPro USB links, run the following in an authorized PowerShell session. The vendor ID limits the change to the lab's GoPro hardware.

```powershell
$goPros = Get-NetAdapter | Where-Object {
    $_.InterfaceDescription -like '*UsbNcm*' -and $_.Status -eq 'Up' -and
    $_.PnPDeviceID -like 'USB\VID_2672&*'
}
foreach ($goPro in $goPros) {
    Get-NetConnectionProfile -InterfaceIndex $goPro.ifIndex |
        Where-Object NetworkCategory -eq 'Public' |
        Set-NetConnectionProfile -NetworkCategory Private
}
Get-NetFirewallRule -PolicyStore ActiveStore -DisplayName '*GoPro*' | Select-Object DisplayName, Enabled, Profile, Direction, Action
```

Recheck every interface after reconnecting either camera. The Python station process receives inbound UDP on the GoPro interfaces. An allow rule for the GoPro desktop utility alone does not grant that access to the station. If control succeeds but video times out, check the effective policy for the station process and its UDP ports with lab IT.

### Two-camera validation

With both NCM links Up, the station inventory should contain two serial-labeled HERO13s even when DirectShow lists a single virtual GoPro. Point the cameras at different scenes, assign Side and Rear, and verify simultaneous previews before and after navigation and rescan. Record a short session and play both output files to confirm their views. Unplug one GoPro and rescan. The other should retain its ID, assignment and feed. Reconnect, rescan and repeat the preview and recording checks.

### Standalone HERO13 USB bench test

From `station-service` on Windows, use the existing Python environment with OpenCV and NumPy, and an FFmpeg executable on PATH. Point the two cameras at visibly different subjects.

```powershell
.\.venv\Scripts\python.exe -m open_gopro_dual_test --discover-only
.\.venv\Scripts\python.exe -m open_gopro_dual_test --preview --output gopro-bench-results
```

Discovery reads the active GoPro NCM interfaces and queries `/gopro/camera/info` and `/gopro/camera/state` over HTTP port 8080, binding requests to each adapter's host IPv4 address. For serial suffix `xyz`, GoPro's wired address is `172.2x.1yz.51`. The tool verifies that mapping against the returned **full serial** before issuing stream commands. GoPro's SDK also supports discovery via `_gopro-web._tcp.local.`. [GoPro wired SDK](https://github.com/gopro/OpenGoPro/blob/main/demos/python/sdk_wireless_camera_control/open_gopro/gopro_wired.py)

GoPro supports USB Webcam mode over UDP MPEG-TS and RTSP. On the lab's HERO13 firmware, the tested RTSP request with a resolution override returned an invalid-parameter error. The verified path follows GoPro's multi-webcam example: release wired remote-control mode, bind a UDP receiver per adapter, and send `/gopro/webcam/start?port=<host-port>` to each camera. Each receiver forwards packets only from its paired camera IP to its own FFmpeg decoder. Both cameras use the Open GoPro HTTP API directly, independent of the desktop utility. [Official multi-webcam demo](https://github.com/gopro/OpenGoPro/tree/main/demos/python/multi_webcam) · [GoPro streaming protocols](https://gopro.github.io/OpenGoPro/docs/faq/)

The full test starts A, starts B, checks five seconds of simultaneous decoded frames, stops A, checks five seconds of B alone, restarts A, rechecks both serials and observes both streams for five more seconds. It releases both test streams on exit. Use `--release-active FULL_SERIAL` only when an existing Webcam feed on that camera is available for the test. Omit `--preview` for a headless run.

Each run writes a new directory with serial-labeled JPEGs, FFmpeg logs and `report.json`. The report records receiver endpoints, frame counts, a difference measurement on unlabeled images, B's longest decoded-frame gap, restart identities, and final Webcam statuses. State 0 means Off, 1 means Idle and 2 means high-power Webcam streaming. These measurements validate host-side capture for the bench interval. [GoPro Webcam status definitions](https://gopro.github.io/OpenGoPro/python_sdk/api.html)

## Session files

```text
sessions/<session_id>/
├── metadata.json
├── analysis_status.json
├── raw/                  # side.mp4/rear.mp4 and per-frame timestamp CSVs
├── openpose/<view>/json/ # BODY_25 *_keypoints.json
├── labeled-videos/       # <view>_labeled.avi
├── analysis/<view>/      # metrics CSV, summary JSON, plots/
└── logs/                 # per-view OpenPose logs
```

The pipeline is `raw video → OpenPose JSON → posture metrics and summary → Session Analysis API`. Analysis uses the recording's timestamp CSV when available; otherwise it falls back to 30 FPS.

## Posture measures

| View | Measure | Plain-language ergonomic definition |
| --- | --- | --- |
| Side | Neck flexion/extension | Forward or backward cervical bending away from neutral alignment. |
| Side | Forward trunk lean | Forward bending of the torso away from an upright posture. |
| Rear/rear-oblique | Lateral trunk lean | Side-bending of the torso away from neutral vertical alignment. |
| Rear/rear-oblique | Shoulder hiking | Elevation of one or both shoulders from a relaxed position. |

These are ergonomic descriptions, not clinical diagnoses. See AAO's [Ergonomics Simplified](https://www.aao.org/young-ophthalmologists/yo-info/article/ergonomics-simplified) and NIOSH's [About Ergonomics and Work-Related Musculoskeletal Disorders](https://www.cdc.gov/niosh/ergonomics/about/index.html) for background on neutral posture and awkward postures.

Session Analysis exposes RULA-aligned posture categories for neck flexion/extension and forward trunk posture, plus project-detected side-bending and raised-shoulder adjustments. The API returns `category_distribution` and `reference_zone_exposure` for each posture. The reference zone is neck flexion in RULA posture score 1, approximately upright trunk posture, no side-bending adjustment, or the Neutral shoulder class, respectively. Forward trunk uses a project-specific ±5° tolerance around zero for the upright category. The project applies the side-bending adjustment at 5° of absolute lateral tilt or more and detects a raised shoulder at an elevation increase of 18% of hip width or more.

Category and reference-zone percentages use valid tracked time. The API reports valid tracking as a separate percentage of session time. Exposure percentages are `null` when tracking is unavailable. Legacy binary threshold exposure fields remain for backward compatibility and are deprecated. The prototype automates selected RULA components and does not calculate the complete RULA grand score.

Recording stops → per-view OpenPose BODY_25 JSON → posture metrics and category summaries → Reference Zone exposure and time-series API. The first 10 seconds of recorded frames supply the personal baseline. Session detail identifies playable raw views in `review_media_views`; `available_views` may also include views with analysis artifacts alone.

## API workflow

Routes accept one of two credentials. A **browser** cookie comes from `POST /auth/login`, and a **native** Bearer token from `POST /auth/token`. Camera, recording, OpenPose-status and frame routes are *station-only*: they accept only the browser cookie and return `403` to a Bearer token. Session list, detail, status, plots, metrics and analysis routes accept either credential, subject to ownership. `GET /health` needs no credential.

- `POST /auth/login` accepts JSON with `email` and `password` and sets the browser cookie. It is the browser counterpart of the native `POST /auth/token`; both verify passwords with the same function against the same database and return the same generic 401. `POST /auth/logout` revokes the current browser or native credential.
- `POST /admin/invitations` creates a single-use resident invitation. The browser posts the token in JSON to `/auth/invitations/preview` and `/auth/invitations/accept`. Invitation links put the token in the URL fragment so it stays out of normal HTTP request URLs.
- `GET /health` returns `{"status":"ok"}`. `GET /openpose/status` reports whether the configured OpenPose backend is `ready`, `not_configured` or `unavailable`.
- `GET /cameras` reads the cached camera inventory; `POST /cameras/rescan` refreshes it. `GET /cameras/{camera_id}/preview` streams MJPEG from the station-owned capture, and `GET /cameras/diagnostics` returns the plain-text diagnostic. `GET`/`PUT /camera-config` reads or saves assignments.
- `POST /sessions/start` and `/sessions/stop` record a session; stop starts analysis in the background. `GET /sessions/current` reports the active recording.
- `GET /sessions` and `/sessions/{session_id}` provide saved session history and details. Residents receive only their own sessions; administrators receive all, with `owner_email`. Any other resident's or an unassigned session ID returns `404`.
- `PUT /admin/sessions/{session_id}/owner` assigns an unassigned legacy session (administrators only).
- `GET /sessions/{session_id}/analysis/frame` takes `view=side` or `rear` and exactly one of `frame` or `time_seconds`. The first selects an exact index; the second uses that view’s frame timestamps on the session clock. Older sessions may supply times in the posture CSV. Missing timing produces an unavailable-sync response. Authorized desktop requests receive JPEGs.
- `GET /sessions/{session_id}/analysis/metrics/{metric}` returns one posture's time series. The metric is `neck_flexion_extension`, `forward_trunk_lean`, `lateral_trunk_lean` or `shoulder_hiking`. `GET /sessions/{session_id}/analysis/{view}/plots/{filename}` serves a generated plot image.
- `GET /sessions/{session_id}/analysis-status` reports progress.
- `POST /sessions/{session_id}/analyze` starts the full OpenPose pipeline. `POST /sessions/{session_id}/analysis/{view}/retry` reruns posture analysis from existing JSON without rerunning OpenPose.

## Native API and review media

An Expo client uses its configured HTTPS API URL and sends `POST /auth/token` with JSON `email` and `password`. The endpoint requires HTTPS, except loopback with `AUTH_ALLOW_INSECURE_LOCAL_HTTP=1`. It refuses requests that carry browser `Origin` or `Sec-Fetch-Site` headers with `403`, so browsers must use `/auth/login`. It uses the returned `access_token` as `Authorization: Bearer <token>` for `GET /auth/me`, `GET /sessions`, session detail, analysis status, and metric time series. Tokens expire after one hour. Reauthenticate on expiry. Keep the token in memory or use platform-backed secure storage if persistence is needed. Call `POST /auth/logout` to revoke the token.

Native clients do not perform station camera or recording operations. Session detail returns `review_media_available: false` for native clients today. The workstation interface can still fetch selected frames and plots for authorized sessions while the local files are present. Raw and labeled video stay on the recording station. A shared service can centralize identities, ownership, summaries, and time series, then add optional compressed review uploads. The mobile UI should only show selected-frame controls when the API advertises accessible review media.

## Mobile HTTPS gateway

Phones cannot reach this backend directly. It listens on loopback, and native sign-in requires HTTPS. `mobile_gateway.py` is a development-only TLS reverse proxy:

```text
Physical phone -> https://<LAN-IP>:8443 (mobile_gateway.py, 0.0.0.0) -> http://127.0.0.1:8000 (this backend)
```

- It forwards only the routes the app uses: `GET /health`, `POST /auth/token`, `GET /auth/me`, `POST /auth/logout`, `GET /sessions`, and `GET` session detail, analysis status, metric time series and frame. Every other route returns `404` from the gateway.
- It forwards `Authorization`, `Content-Type`, the body and the query unchanged. It adds `X-Forwarded-Proto: https` and the phone's `X-Forwarded-For`, which Uvicorn trusts from `127.0.0.1` by default. It logs method, path and status only.
- Never start a second `uvicorn app:app` for mobile. Each backend process starts its own camera manager and would compete for the GoPros.
- It uses `station-lan.pem` and `station-lan-key.pem` in this folder. Both are Git-ignored mkcert files for the current LAN IPv4 address. `--make-cert` creates them, `--url` prints the mobile URL, and `--check` tests a prompted login through the URL in `resident-mobile/.env.local`. `MOBILE_GATEWAY_HOST`, `MOBILE_GATEWAY_PORT` and `MOBILE_GATEWAY_UPSTREAM` override the detected address, the port `8443` and the upstream `http://127.0.0.1:8000`.
- Phone certificate trust, the firewall rule, and IP changes are covered in the [mobile guide](../resident-mobile/README.md#phone-sign-in-over-https).

## Tests

From `station-service/`:

```powershell
python -m unittest discover
```

The suite uses simulated cameras, temporary databases and fixture sessions. The manual hardware diagnostic `python test_camera.py` runs only when invoked directly and writes images to a fresh system temporary directory.

For an end-to-end lab check, record a session on the desktop as a resident and wait for analysis to finish. Then run `python lab_acceptance.py --api http://127.0.0.1:8000 --origin http://127.0.0.1:5173` with the backend running. It prompts for passwords without echo and checks the desktop and native APIs against that session. Run it again with `--restart-check` after restarting FastAPI to confirm persistence.

## A beginner's guide to the tools

When you click **Start** on the New Session page, the browser sends a request to the station computer. The program in this folder receives that request and starts saving video from the configured cameras. That program is the **backend**. Its **API** is the set of requests it understands, such as “start recording” or “show my saved sessions.”

### What each tool does

| Tool | Its job at the station |
| --- | --- |
| Python | The language the developers use to write the station's instructions. Files ending in `.py` contain Python code. |
| venv and pip | `venv` creates a folder called `.venv` where this project can keep its own Python tools. `pip` installs the packages (reusable code) listed in [requirements.txt](./requirements.txt). |
| Uvicorn and FastAPI | Uvicorn listens for incoming requests. FastAPI matches each request to the Python instructions that handle it and sends the result back. |
| OpenCV | Reads individual pictures, called *frames*, from the cameras. The station uses those frames to show a live preview and save video recordings. |
| OpenPose | Examines a recorded frame and estimates where points such as the neck, shoulders and hips appear in the picture. The station's Python analysis uses those positions to calculate posture measurements. |
| NumPy, pandas and Matplotlib | NumPy helps with calculations on many numbers, pandas works with tables of measurements, and Matplotlib draws plots from the results. |
| SQLite, SQLAlchemy and Alembic | SQLite keeps account records in a local database file by default. SQLAlchemy lets Python read and write those records. Alembic updates the database structure when the software needs a change, such as adding a column. |

In a saved session, an MP4 file holds the video. A **CSV** is a text table, much like a spreadsheet. The timestamp CSV records when each frame was captured. A **JSON** file stores labeled values. For example, OpenPose writes JSON files containing the body points it found in each frame.

### How to read a little Python

The station has a simple way to answer “Are you running?” These three lines come from [app.py](./app.py).

```python
@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
```

- `@app.get("/health")` tells FastAPI to use the instructions below when someone asks to read the address ending in `/health`. Reading an address in a browser sends this kind of request, called a **GET**.
- `def health()` names a small set of instructions, called a *function*. The empty parentheses mean it needs no inputs. The arrow and `dict[str, str]` describe its answer as a collection of text labels paired with text values.
- The colon at the end of the `def` line starts the instructions. The spaces before `return` show that line belongs to the function. It sends back one pair: the label `"status"` and the value `"ok"`.

### How to read the startup command

PowerShell is where you type commands on Windows. After completing the [setup steps](#setup-and-start), with the project's Python environment active and PowerShell in the `station-service` folder, the line that starts the backend is:

```powershell
python -m uvicorn app:app --reload --host 127.0.0.1 --port 8000
```

- `python -m uvicorn` asks Python to run the installed Uvicorn server.
- In `app:app`, the first `app` points to the file `app.py`. The second is the name of the FastAPI application inside that file.
- `--reload` restarts the server when you edit its Python code during development.
- `--host 127.0.0.1` means “listen on this computer.” `--port 8000` selects the numbered connection where the server listens.

With the server running, open the [local health check](http://127.0.0.1:8000/health) in a browser on the station. Seeing `{"status":"ok"}` means the backend answered your request. When you are finished, press **Ctrl+C** in the PowerShell window that started it.
