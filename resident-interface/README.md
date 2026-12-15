# Resident Interface

The resident-facing React/Vite app provides these pages:

| Page | Purpose |
| --- | --- |
| Log In | Sign in with an invited resident account or a bootstrapped admin account. |
| Home | View the latest authorized session. Administrators can create invitation links. |
| Neutral Posture | Practice with the Side or Rear preview and center guide before establishing a baseline. |
| New Session | Name, start, monitor and stop a recording. Hold neutral for the first 10 recorded seconds. |
| Session Analysis | Browse saved sessions, metrics, and plots. |
| Cameras | Preview cameras and configure Side/Rear assignments. |

## Source guide

| Path | Responsibility |
| --- | --- |
| `src/App.jsx` | Page routes. |
| `src/components/` | Shared application shell and small display components. |
| `src/pages/` | Resident pages and invitation/login screens. |
| `src/auth.jsx`, `src/stationApi.js` | Identity from `/auth/me`, browser credentials, and the configurable API URL. |
| `src/styles.css` | Application styles. |
| `package.json` | Vite scripts and React dependencies. |

## Run and build

Set up the database and first administrator using the [station service instructions](../station-service/README.md). After that, [start-station.cmd](../start-station.cmd) starts FastAPI and this interface together. To run the interface on its own, start FastAPI separately, then run:

```powershell
npm.cmd ci
npm.cmd run dev -- --host 127.0.0.1
```

Open [the local station interface](http://127.0.0.1:5173). By default the browser calls the same host on port 8000. Set `VITE_STATION_API_URL` before starting Vite or building to override it. For a same-origin HTTPS deployment, one option is `VITE_STATION_API_URL=/api` with a reverse proxy forwarding `/api/*` to FastAPI without the prefix.

If port 5173 is in use, stop the other Vite instance or start Vite on a different port and set `AUTH_WEB_ORIGIN` to the matching address before restarting FastAPI. For local HTTP, use the same hostname in the browser and the API URL so the browser can send the session cookie.

Create a production bundle with:

```powershell
npm.cmd run build
```

The backend owns the physical cameras. The browser does not open camera devices directly. CameraPreview subscribes to the station MJPEG endpoint. PreviewFrame aligns CalibrationOverlay to the visible image, including when the preview has letterbox bars. Neutral Posture enables the guide by default; Cameras and recorded-frame review offer it on demand.

## Read a completed session

Reference Zone donuts summarize valid tracked time inside and outside each posture’s reference zone. Check trial coverage separately. Select a posture to see category percentages, the associated RULA component or adjustment, and its time series. Click a point or use the chart’s arrow keys. Neck and forward trunk open the exact Side frame; shoulder hiking and lateral trunk open Rear. Switching views keeps the chart time and asks for the nearest frame in the other recording. A single-camera session shows its available view. The calibration guide can be toggled on either image.

## Invite a resident for testing

1. Log in as the admin and open **Invite Users** on Home.
2. Enter a new test resident email and select **Create Invitation**, then **Copy Link**.
3. Open the link in a separate browser profile, confirm the invited email, set a password, and select **Create Account**. Log in with the new credentials.
4. Repeat with a second email to test data isolation. Each resident sees only their own saved sessions, and the admin table identifies the resident who owns each session.

## Develop with a demo Session Analysis recording

With the station-service virtual environment and React dependencies installed, run these commands from the repository root in one PowerShell terminal:

```powershell
cd station-service
.\.venv\Scripts\python.exe demo_session.py create
$env:AUTH_ALLOW_INSECURE_LOCAL_HTTP = "1"
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000 --lifespan off
```

If the backend from this checkout is already running on port 8000, run `demo_session.py create` and refresh the session list.

In a second PowerShell terminal at the repository root, start React:

```powershell
cd resident-interface
npm.cmd run dev -- --host 127.0.0.1
```

Log in as an administrator, open [Session Analysis](http://127.0.0.1:5173/history), and select **DEMO — RULA UI Test**. Existing fixtures have no owner and appear only in the admin history. Select each posture card and click points on its time series to see the corresponding labeled demo frames.

The script creates an ignored local session with prewritten posture CSVs and synthetic video clips. It requires neither OpenPose nor a GPU. The `--lifespan off` launch option skips camera startup for this Session Analysis preview.

When finished, run this from `station-service/` and refresh Session Analysis:

```powershell
.\.venv\Scripts\python.exe demo_session.py remove
```

## A beginner's guide to the tools

When you choose **Rear** on the Neutral Posture page, two parts of the project work together. The **frontend** is the part you see in the browser. It draws the camera selector and displays the picture. The **backend** is the program running on the station computer. It manages the cameras and supplies the video. This folder contains the browser frontend. The phone app lives in [resident-mobile](../resident-mobile/), and the backend lives in [station-service](../station-service/).

### What each tool does

| Tool | What it does in this project |
| --- | --- |
| JavaScript | The language used to give the browser instructions, such as which camera picture to display after you make a selection. |
| React | Helps developers build a screen from reusable pieces called *components*. A component can be as small as a heading or as large as the camera preview. React updates the screen when a value such as the selected camera changes. |
| HTML, JSX and CSS | HTML describes the parts of a web page, such as headings and buttons. JSX lets developers write HTML-like elements inside JavaScript. CSS sets their appearance, including size, spacing and color. |
| Node.js | Runs JavaScript on the developer's computer outside the browser. Here it runs the tools that prepare the website for the browser. The station's camera service runs separately using Python. |
| npm | A tool included with Node.js. It installs *packages* (code the project uses) and runs named tasks. This folder's [package.json](./package.json) lists both. |
| Vite | Starts a local copy of the website that updates as you edit. It also prepares the files for the finished website when you run the build command. |
| React Native and Expo | The phone app uses React Native to build screens from phone controls. Expo supplies tools to start the app during development and try it on a phone. You can work on the browser interface using React and Vite alone. |
| TypeScript | The phone app uses this form of JavaScript to describe what kind of value is expected. For example, a camera label is text. TypeScript can flag a number used in its place before you run the app. |

### How to read a little React code

Here is a simplified version of the project's [SectionHeader component](./src/components/SectionHeader.jsx). Read this as an example of what goes in a `.jsx` file.

```jsx
function SectionHeader({ title }) {
  return <h2>{title}</h2>
}
```

If a page includes `<SectionHeader title="Neutral Posture" />`, the resident sees the heading **Neutral Posture**. Here is how to read the symbols in the example.

- `function SectionHeader` names a reusable set of instructions. The parentheses hold its inputs. Here, `{ title }` picks out the input named `title`.
- `title="Neutral Posture"` supplies the text for this particular heading. Another page can supply different text to the same component.
- `return` gives React the piece of the screen to display. The tags `<h2>` and `</h2>` mark the start and end of a heading. Between them, `{title}` inserts the supplied text.

### How to read a startup command

PowerShell is a Windows *terminal*, a window where you type commands. For example, with the project's dependencies installed, these two lines start the browser frontend from the repository's top folder. Press Enter after each line.

```powershell
cd resident-interface
npm.cmd run dev
```

`cd` means “change directory” and moves you into this app's folder. `npm.cmd` invokes npm on Windows, `run` asks it to perform a named task, and `dev` is the task that starts Vite. Open the local address Vite prints to see the website. Press **Ctrl+C** in that terminal to stop it. Features that use cameras or saved sessions also need the station backend running.
