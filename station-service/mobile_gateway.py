"""Development-only HTTPS gateway for the resident mobile app.

    phone --HTTPS--> 0.0.0.0:8443 (this gateway) --HTTP--> 127.0.0.1:8000 (the one station backend)

The backend keeps running once, on loopback; a second TLS copy of app:app would start its own
camera manager and fight the first over the GoPros. Uvicorn trusts X-Forwarded-Proto/-For from
127.0.0.1 by default, so the backend sees `https` and the phone's address for rate limiting.
Only the routes the mobile app calls are forwarded. Nothing logs bodies, query strings, or headers.

    python mobile_gateway.py              serve on 0.0.0.0:8443
    python mobile_gateway.py --make-cert  create station-lan.pem for the current LAN address (mkcert)
    python mobile_gateway.py --url        print the mobile API URL
    python mobile_gateway.py --check      log in through the URL in resident-mobile/.env.local
"""
from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

SERVICE_DIR = Path(__file__).resolve().parent
CERT_FILE = SERVICE_DIR / "station-lan.pem"
KEY_FILE = SERVICE_DIR / "station-lan-key.pem"
MOBILE_ENV_FILE = SERVICE_DIR.parent / "resident-mobile" / ".env.local"
UPSTREAM = os.environ.get("MOBILE_GATEWAY_UPSTREAM", "http://127.0.0.1:8000").rstrip("/")
PORT = int(os.environ.get("MOBILE_GATEWAY_PORT", "8443"))
MAX_BODY = 64 * 1024

ID = r"[^/]+"
ROUTES = [
    ("GET", "/health"),
    ("POST", "/auth/token"),
    ("GET", "/auth/me"),
    ("POST", "/auth/logout"),
    ("GET", "/sessions"),
    ("GET", f"/sessions/{ID}"),
    ("GET", f"/sessions/{ID}/analysis-status"),
    ("GET", f"/sessions/{ID}/analysis/metrics/{ID}"),
    ("GET", f"/sessions/{ID}/analysis/frame"),
]
REQUEST_HEADERS = {"authorization", "content-type", "accept", "accept-language", "user-agent", "host"}
DROPPED_RESPONSE_HEADERS = {
    "connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade",
    "proxy-authenticate", "content-length", "content-encoding", "set-cookie", "server", "date",
}

log = logging.getLogger("mobile_gateway")


def allowed(method: str, path: str) -> bool:
    return any(method == m and re.fullmatch(p, path) for m, p in ROUTES)


@asynccontextmanager
async def lifespan(app: Starlette):
    async with httpx.AsyncClient(base_url=UPSTREAM, timeout=30, follow_redirects=False) as client:
        app.state.client = client
        yield


async def proxy(request: Request) -> Response:
    method, path = request.method, request.url.path
    if not allowed(method, path):
        log.info("%s %s -> 404 (not a mobile route)", method, path)
        return JSONResponse({"detail": "Not found."}, status_code=404)
    body = await request.body()
    if len(body) > MAX_BODY:
        return JSONResponse({"detail": "Request too large."}, status_code=413)

    headers = {k: v for k, v in request.headers.items() if k in REQUEST_HEADERS}
    headers["x-forwarded-proto"] = "https"
    if request.client:
        headers["x-forwarded-for"] = request.client.host
    raw_path = (request.scope.get("raw_path") or path.encode()).split(b"?", 1)[0]  # keep %-encoding as sent
    target = raw_path.decode("latin-1") + (f"?{request.url.query}" if request.url.query else "")
    try:
        upstream = await request.app.state.client.request(method, target, headers=headers, content=body)
    except httpx.TimeoutException:
        log.warning("%s %s -> 504 (station API timed out)", method, path)
        return JSONResponse({"detail": "The station API timed out."}, status_code=504)
    except httpx.HTTPError as error:
        log.warning("%s %s -> 502 (%s; is the backend running on %s?)", method, path, type(error).__name__, UPSTREAM)
        return JSONResponse({"detail": "The station API is not running."}, status_code=502)

    log.info("%s %s -> %d", method, path, upstream.status_code)
    passthrough = [(k, v) for k, v in upstream.headers.multi_items() if k.lower() not in DROPPED_RESPONSE_HEADERS]
    response = Response(upstream.content, status_code=upstream.status_code)
    response.raw_headers = [
        *[(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in passthrough],
        (b"content-length", str(len(upstream.content)).encode()),
    ]
    return response


app = Starlette(
    routes=[Route("/{path:path}", proxy, methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])],
    lifespan=lifespan,
)


# ---- workstation helpers -------------------------------------------------------------------

def lan_ipv4() -> str | None:
    """The address of the adapter holding the default route (Wi-Fi/Ethernet, not GoPro UsbNcm links).

    Connecting a UDP socket sends nothing; it only asks Windows which interface it would route through.
    Override with MOBILE_GATEWAY_HOST when the default route is the wrong network.
    """
    override = os.environ.get("MOBILE_GATEWAY_HOST", "").strip()
    if override:
        return override
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            address = probe.getsockname()[0]
        except OSError:
            return None
    parsed = ipaddress.ip_address(address)
    return None if parsed.is_loopback or parsed.is_link_local or parsed.is_unspecified else address


def mobile_url() -> str | None:
    host = lan_ipv4()
    return f"https://{host}:{PORT}" if host else None


def certificate_names() -> set[str]:
    try:
        decoded = ssl._ssl._test_decode_cert(str(CERT_FILE))  # stdlib PEM parser; avoids a dependency
    except (OSError, ssl.SSLError, AttributeError):
        return set()
    return {value for _kind, value in decoded.get("subjectAltName", ())}


def configured_mobile_url() -> str | None:
    try:
        lines = MOBILE_ENV_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key.strip() == "EXPO_PUBLIC_API_BASE_URL":
            return value.strip().strip("\"'").rstrip("/") or None
    return None


def find_mkcert() -> str | None:
    found = shutil.which("mkcert")
    if found:
        return found
    winget = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet"
    for candidate in [winget / "Links" / "mkcert.exe", *(winget / "Packages").glob("FiloSottile.mkcert*/mkcert*.exe")]:
        if candidate.is_file():
            return str(candidate)
    return None


def mkcert_ca_root() -> Path | None:
    mkcert = find_mkcert()
    if not mkcert:
        return None
    out = subprocess.run([mkcert, "-CAROOT"], capture_output=True, text=True, check=False).stdout.strip()
    return Path(out) if out else None


def make_cert() -> int:
    mkcert, host = find_mkcert(), lan_ipv4()
    if not mkcert:
        print("mkcert was not found. Install it with: winget install FiloSottile.mkcert")
        return 1
    if not host:
        print("No LAN IPv4 address found. Connect Wi-Fi/Ethernet, or set MOBILE_GATEWAY_HOST.")
        return 1
    names = [host, "localhost", "127.0.0.1"]
    result = subprocess.run([mkcert, "-cert-file", str(CERT_FILE), "-key-file", str(KEY_FILE), *names], check=False)
    if result.returncode:
        return result.returncode
    print(f"\nCertificate for {', '.join(names)} written to {CERT_FILE.name} (key: {KEY_FILE.name}, Git-ignored).")
    print(f"Install this CA certificate on the phone (never the key): {mkcert_ca_root() / 'rootCA.pem'}")
    return 0


def preflight() -> bool:
    url, host = mobile_url(), lan_ipv4()
    if not (CERT_FILE.is_file() and KEY_FILE.is_file()):
        print(f"Missing {CERT_FILE.name}/{KEY_FILE.name}. Run: .venv\\Scripts\\python.exe mobile_gateway.py --make-cert")
        return False
    names = certificate_names()
    print(f"Mobile API:  {url or 'no LAN address found'}  ->  {UPSTREAM}")
    if host and names and host not in names:
        print(f"WARNING: the certificate covers {sorted(names)}, not {host}. The phone will reject it.")
        print("         Regenerate with: .venv\\Scripts\\python.exe mobile_gateway.py --make-cert")
    configured = configured_mobile_url()
    if url and configured and configured != url:
        print(f"WARNING: resident-mobile/.env.local has {configured}; set EXPO_PUBLIC_API_BASE_URL={url}")
        print("         and restart Metro (npm.cmd start -- --lan --clear).")
    return True


def check() -> int:
    base = configured_mobile_url()
    if not base:
        print(f"EXPO_PUBLIC_API_BASE_URL is not set in {MOBILE_ENV_FILE}.")
        return 1
    ca_root = mkcert_ca_root()
    ca_file = ca_root / "rootCA.pem" if ca_root else None
    if not ca_file or not ca_file.is_file():
        print("mkcert's rootCA.pem was not found, so the certificate cannot be verified.")
        return 1
    verify = ssl.create_default_context(cafile=str(ca_file))  # real verification against the phone's CA
    print(f"Testing {base} (trusting {ca_file})")
    with httpx.Client(base_url=base, verify=verify, timeout=15) as client:
        try:
            anonymous = client.get("/auth/me")
        except httpx.HTTPError as error:
            print(f"GET /auth/me failed to connect: {type(error).__name__}: {error}")
            return 1
        print(f"GET  /auth/me  (no token)  -> {anonymous.status_code}  {'OK: reachable' if anonymous.status_code == 401 else ''}")
        email = input("Email: ").strip()
        password = getpass.getpass("Password (not echoed): ")
        login = client.post("/auth/token", json={"email": email, "password": password})
        del password
        print(f"POST /auth/token           -> {login.status_code}")
        if login.status_code != 200:
            return 1
        token = login.json().get("access_token")
        print(f"     access token returned: {bool(token)}")
        me = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
        print(f"GET  /auth/me  (Bearer)    -> {me.status_code}  {json.dumps(me.json()) if me.status_code == 200 else ''}")
        sessions = client.get("/sessions", headers={"Authorization": f"Bearer {token}"})
        count = len(sessions.json().get("sessions", [])) if sessions.status_code == 200 else "-"
        print(f"GET  /sessions             -> {sessions.status_code}  sessions visible: {count}")
        client.post("/auth/logout", headers={"Authorization": f"Bearer {token}"})
        print("     test token revoked")
        return 0 if me.status_code == 200 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--url", action="store_true", help="print the mobile API URL and exit")
    group.add_argument("--make-cert", action="store_true", help="create the TLS certificate with mkcert")
    group.add_argument("--check", action="store_true", help="test login through .env.local's URL")
    args = parser.parse_args()
    if args.url:
        url = mobile_url()
        print(url or "unavailable (no LAN address)")
        return 0 if url else 1
    if args.make_cert:
        return make_cert()
    if args.check:
        return check()

    if not preflight():
        return 1
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it would log full URLs, query strings included
    uvicorn.run(
        app, host="0.0.0.0", port=PORT, ssl_certfile=str(CERT_FILE), ssl_keyfile=str(KEY_FILE),
        access_log=False, proxy_headers=False, log_level="info",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
