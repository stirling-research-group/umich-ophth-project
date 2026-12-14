# Resident Mobile

An Expo SDK 58 and TypeScript app for reviewing session results on iPhone and Android. Residents and administrators use their existing station accounts. The station API determines which sessions each user can open.

## Install and start

Use Node.js 22.13 or newer. Start your HTTPS station API using the steps below and verify its `/health` endpoint from the phone before signing in. From the repository root in PowerShell:

```powershell
cd resident-mobile
npm.cmd ci
if (-not (Test-Path .env.local)) { Copy-Item .env.example .env.local }
```

Open `.env.local` and set `EXPO_PUBLIC_API_BASE_URL` to the HTTPS address that worked on the phone, without `/health`. Replace the entire sample address shown here:

```dotenv
EXPO_PUBLIC_API_BASE_URL=https://station-dev.example.edu:8443
```

Include any API path prefix. Treat this value as public app configuration. After changing it, restart Metro and reload the project in Expo Go.

```powershell
npm.cmd start -- --lan
```

Expo's `--lan` starts Metro, which delivers the app to the phone. The station API runs in a separate terminal. Set up the identity database and accounts using the [station-service instructions](../station-service/README.md). Mobile sign-in uses `POST /auth/token`, which requires HTTPS outside the backend's local loopback development mode.

## Connect a phone to the development API

On a physical phone, `127.0.0.1` refers to the phone itself. For LAN development, use a reachable workstation address or DNS name covered by the trusted HTTPS certificate.

Run `ipconfig` on the lab PC and read the IPv4 address of the Wi-Fi or Ethernet adapter connected to the phone's network. The GoPro UsbNcm adapters are separate camera links. From the activated station-service environment, the following command listens on all IPv4 interfaces for a connectivity check or as the upstream for a local HTTPS proxy.

```powershell
python -m uvicorn app:app --host 0.0.0.0 --port 8000
```

For a connectivity check, open `http://<lab-PC-LAN-IPv4>:8000/health` on the phone. For sign-in, set `EXPO_PUBLIC_API_BASE_URL` to the trusted **HTTPS** endpoint described below. The existing `AUTH_ALLOW_INSECURE_LOCAL_HTTP=1` exception applies only to loopback development. Put only the public API URL in the Expo environment file.

### Shared account contract

Accept one invitation on desktop, then use the same email and password on either client. Both password endpoints verify the same Argon2id hash in the configured station identity database (default `station-service/auth.sqlite3`). Desktop login returns HTTP 204 and an HttpOnly cookie. Mobile login at `POST /auth/token` returns HTTP 200 with this JSON shape:

```json
{"access_token":"<opaque session token>","token_type":"bearer","expires_in":3600}
```

The app stores the token in Expo SecureStore and sends it as `Authorization: Bearer <token>`. With either the cookie or the Bearer token, `GET /auth/me` returns the same account:

```json
{"id":"<user ID>","email":"resident@umich.edu","role":"resident"}
```

Administrator accounts receive `"role":"admin"`.

### Phone sign-in over HTTPS

The station accepts `POST /auth/token` and Bearer requests only over HTTPS. The one exception is loopback (`AUTH_ALLOW_INSECURE_LOCAL_HTTP=1` with the API and client both on the workstation). The app also accepts only an `https://` API address. A phone on the lab network therefore needs a TLS certificate it trusts for the workstation's address. Plain `http://<lab-PC-IP>:8000` is for the `/health` check only.

1. **Find the lab PC address.** In PowerShell on the lab PC, run `ipconfig`. Use the **IPv4 Address** of the Wi-Fi or Ethernet adapter on the same network as the phone (for example `10.0.0.153`). Ignore the GoPro `UsbNcm`/RNDIS adapters, which are point-to-point camera links. The address can change after a reboot or network change, so check it at the start of each session.
2. **Create a certificate for that address.** Any certificate whose issuing CA the phone trusts works. With [mkcert](https://github.com/FiloSottile/mkcert), from `station-service/`:

   ```powershell
   mkcert -install
   mkcert -cert-file station-lan.pem -key-file station-lan-key.pem 10.0.0.153 localhost 127.0.0.1
   ```

   Keep the key out of Git. `*.pem` must not be committed.
3. **Trust the CA on the phone.** Run `mkcert -CAROOT` to find `rootCA.pem`. Send that file (the CA certificate, never a key) to the phone.
   - **iPhone:** install it under Settings › General › VPN & Device Management. Then enable it under Settings › General › About › Certificate Trust Settings.
   - **Android:** Expo Go does not trust user-installed CAs. Use a native development build that trusts the CA, or a certificate from a publicly trusted CA for a DNS name that resolves to the lab PC.
4. **Run the API with TLS** from `station-service/` with the virtual environment active:

   ```powershell
   python -m uvicorn app:app --host 0.0.0.0 --port 8443 --ssl-certfile station-lan.pem --ssl-keyfile station-lan-key.pem
   ```

   Allow inbound TCP 8443 (API) and 8081 (Metro) in Windows Defender Firewall for the **Private** network profile only.
5. **Check from the phone.** Open `https://10.0.0.153:8443/health` in the phone's browser. It must show `{"status":"ok"}` without a certificate warning.
6. **Point the app at it.** In `resident-mobile/.env.local`, set the API address without `/health`. Restart Metro after any change:

   ```dotenv
   EXPO_PUBLIC_API_BASE_URL=https://10.0.0.153:8443
   ```

7. **Start Expo** from `resident-mobile/`: `npm.cmd start -- --lan --clear`. Install Expo Go for SDK 58, then scan the QR code (Camera app on iPhone, Expo Go on Android). If Expo Go on iPhone asks for account pairing, run `npx.cmd expo login` and sign in to Expo Go with the same account. [Expo Go downloads](https://expo.dev/go) · [Expo device setup](https://docs.expo.dev/get-started/start-developing/)

#### Physical-phone test procedure

1. On the desktop station, log in as a resident and record a short session. Wait until Session Analysis shows the analysis as complete.
2. On the phone, log in with the same email and password. **My Sessions** should list that session and no one else's. A wrong password shows “That email or password is incorrect.”
3. Open the session. Check the four Reference Zone cards: green/red percentages and **Trial assessed** should match the desktop. Neck is selected first.
4. Tap each card. The chart, category breakdown, and selected-point details should change to that posture. Tap and drag across the chart. Time, value, and category should follow your finger. The frame area should say the recorded frame is unavailable remotely.
5. Force-quit and reopen the app. You should go straight to My Sessions. Tap **Log out**. You should return to Login, and reopening the app should stay on Login.
6. Log in as a second resident. The first resident's session must not appear. Log in as an administrator. All sessions appear, with owner emails, and legacy sessions are labelled **Unassigned**.
7. Tokens expire after one hour. After that, any request returns you to Login with “Your session expired.”

For an Android emulator, boot it in Android Studio and press `a` in Metro, or run `npm.cmd run android`. The HTTPS certificate must match the hostname or address in the API URL. On macOS, start an Xcode iOS simulator and press `i`.

## Account and media behavior

- The app is review-only. It has no camera, recording, OpenPose, or station-configuration controls.
- `POST /auth/token` returns a one-hour Bearer token. SecureStore saves the token, its expiry time, and the API base URL it belongs to, with `WHEN_UNLOCKED_THIS_DEVICE_ONLY`: iOS Keychain, or Android Keystore-backed storage. It never uses AsyncStorage. The password is never stored. The app reads the user ID, email, and role from `GET /auth/me` after login and on every relaunch.
- Any `401` on an authenticated request clears SecureStore and returns to Login. If the API is unreachable while restoring, the saved token is kept and the app offers retry or logout. Logout clears SecureStore and asks the server to revoke the token. Requests time out after 15 seconds.
- `GET /sessions` decides which sessions appear. Residents receive their own sessions; administrators receive all of them. The app never filters by owner. Administrators see the owner's email, or **Unassigned** for legacy sessions. The list also shows processing, failed, recording, and interrupted states, and supports pull-to-refresh.
- Session Analysis uses `GET /sessions/{id}` for the Reference Zone summaries, category distributions, and trial-assessed percentages. It uses `GET /sessions/{id}/analysis/metrics/{metric}` for the time series and polls `/analysis-status` while analysis is running. All values come from the station unchanged.
- Raw video stays on the station. The station reports `review_media_available: false` to mobile clients, so the app never calls the frame endpoint. It shows “Recorded frame is unavailable remotely for this session.” When the API reports `true`, the same component fetches the frame from `/analysis/frame`.

## Verification

```powershell
npm.cmd run test
npm.cmd run typecheck
npm.cmd run lint
npx.cmd expo export --platform android --output-dir dist/android
npx.cmd expo export --platform ios --output-dir dist/ios
```

The component tests simulate Expo SecureStore and API responses. Use a physical device or emulator to validate native credential persistence, device networking, and touch behavior.

## Deployment beyond development

Provide an approved HTTPS API accessible to devices, organizational access controls and a database deployment, signed mobile builds with distribution identifiers, and device acceptance testing. Store and review session data under the institution’s privacy and retention requirements. Centralize the session catalog and analysis data if residents need access across workstations. Remote image review additionally needs an authorized media-serving path and storage pipeline before the API can advertise available review media.

## A beginner's guide to the tools

When you open the session list on your phone, the app asks the station for the sessions your account can see. The station answers with details such as a session name and whether analysis is complete. The app turns that answer into the list you can tap. The agreed set of requests the phone can make is called an **API**.

### What each tool does

| Tool | Its job in this project |
| --- | --- |
| React and React Native | React organizes the screen into reusable pieces called *components*, such as a session's status badge. React Native supplies the text, buttons and other phone controls those components use on iPhone and Android. |
| TypeScript and TSX | TypeScript is JavaScript with a way to describe what kind of value code expects, such as text for a session name. A file ending in `.tsx` can also describe what appears on screen using tags such as `<Text>`. |
| Node.js and npm | Node.js runs the development tools on your computer. npm installs the project's packages (reusable code) and runs tasks listed in [package.json](./package.json). |
| Expo, Metro and Expo Go | Expo provides the tools to start the mobile project. Metro gathers the app's code and sends it to your phone during development. Expo Go is the app on the phone that opens that code when you scan the QR code. |
| Expo SecureStore | After sign-in, the station issues a temporary token that lets the app request your sessions. SecureStore keeps that token in the phone's protected storage so the app can check whether you're still signed in when you reopen it. |

### How to read one line from the session list

Each row uses this line to show the status of a session. You can find it in [SessionsScreen.tsx](./src/screens/SessionsScreen.tsx).

```tsx
<StatusBadge status={item.analysis_status} />
```

- `<StatusBadge ... />` places a badge on the screen. The closing `/>` ends the tag.
- `item` stands for the session in this row. The dot in `item.analysis_status` means “read the analysis status belonging to this session.”
- The braces `{ }` use the value from that session. `status=` passes it to the badge. For example, when the station sends `complete`, the resident sees **Complete**.

### How to read the phone preview command

After completing [Install and start](#install-and-start), run this in PowerShell from the `resident-mobile` folder whenever you want to open the development preview.

```powershell
npm.cmd start -- --lan
```

`npm.cmd` runs npm on Windows. `start` selects this project's task for starting Expo. The first `--` passes the remaining option to Expo, and `--lan` makes the preview available on the local network. Scan the QR code on a phone connected to that network. Metro supplies the app itself. Signing in and loading sessions also require the station API address configured in `.env.local` to be reachable from the phone. Press **Ctrl+C** in PowerShell to stop the preview.
