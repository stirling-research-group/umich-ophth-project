"""Open GoPro USB/NCM discovery, source-bound control and UDP MPEG-TS decoding."""
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, replace
import errno
import http.client
import ipaddress
import json
import logging
import re
import shutil
import socket
import subprocess
import threading
import time

import cv2
import numpy as np

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class InterruptedFeed:
    host: str
    port: int
    sender: tuple[str, int]


# Process-local evidence of a stream this station started but could not release.
_interrupted: dict[str, InterruptedFeed] = {}
_port_lock = threading.Lock()


@dataclass(frozen=True)
class Camera:
    adapter: str
    index: int
    mac: str
    host: str
    ip: str
    route_error: str | None = None

    def get(self, path):
        conn = http.client.HTTPConnection(self.ip, 8080, timeout=6, source_address=(self.host, 0))
        try:
            conn.request("GET", "/gopro/" + path)
            response = conn.getresponse()
            body = response.read()
            if response.status != 200:
                raise RuntimeError(f"{self.ip} {path}: HTTP {response.status} {body[:200]!r}")
            result = json.loads(body)
            if not isinstance(result, dict):
                raise ValueError(f"{self.ip} {path}: expected a GoPro JSON object")
            if result.get("error", 0):
                raise RuntimeError(f"{self.ip} {path}: GoPro error {result['error']}")
            return result
        finally:
            conn.close()

    def identity(self):
        if self.route_error:
            raise ValueError(self.route_error)
        info = self.get("camera/info")
        serial = info["serial_number"]
        if not isinstance(serial, str) or not re.fullmatch(r"[A-Za-z0-9]+[0-9]{3}", serial):
            raise ValueError(f"{self.ip}: invalid serial")
        if self.ip != f"172.2{serial[-3]}.1{serial[-2:]}.51" or info["model_name"] != "HERO13 Black":
            raise ValueError(f"{self.ip}: model or serial does not match expected USB endpoint")
        return {k: info[k] for k in ("serial_number", "model_name", "firmware_version")}

    def status(self):
        return self.get("webcam/status")["status"]

    def idle(self):
        # Some firmware transiently rejects stop during a mode transition.
        # Exit also takes the camera out of Webcam mode. Verify this on the camera.
        for command in ("webcam/stop", "webcam/exit"):
            try:
                self.get(command)
            except (OSError, RuntimeError, http.client.HTTPException) as exc:
                logger.warning("GoPro release: %s", exc)
        if self.status() not in (0, 1):
            raise RuntimeError(f"{self.ip} still streaming after stop/exit")


def discover():
    script = r"""
    $ErrorActionPreference = 'Stop'
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $addresses = @(Get-NetIPAddress -AddressFamily IPv4)
    $rows = @(foreach ($nic in Get-NetAdapter) {
        if ($nic.Status -eq 'Up' -and $nic.InterfaceDescription -like '*UsbNcm*' -and
            $nic.PnPDeviceID -like 'USB\VID_2672&*') {
            $ips = @($addresses | Where-Object InterfaceIndex -EQ $nic.ifIndex |
                Select-Object IPAddress,PrefixLength)
            [pscustomobject]@{adapter=$nic.Name; index=$nic.ifIndex; mac=$nic.MacAddress; ips=$ips}
        }
    })
    ConvertTo-Json -InputObject $rows -Depth 4 -Compress
    """
    rows = json.loads(subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        encoding="utf-8", timeout=20,
    ))
    cameras = []
    for row in rows:
        adapter = row["adapter"], row["index"], row["mac"]
        routes = []
        for address in row["ips"]:
            host = address["IPAddress"]
            subnet = ipaddress.IPv4Interface(f"{host}/{address['PrefixLength']}").network
            octets = subnet.network_address.packed
            if subnet.prefixlen == 24 and octets[0] == 172 and 20 <= octets[1] <= 29 and 100 <= octets[2] <= 199:
                routes.append(Camera(*adapter, host, str(subnet[51])))
        if len(routes) == 1:
            cameras.extend(routes)
        else:
            cameras.append(Camera(*adapter, "", "", f"{row['adapter']} needs one active GoPro IPv4 subnet."))
    endpoints = [c.ip for c in cameras if c.ip]
    return [replace(c, route_error=f"Multiple GoPro interfaces share {c.ip}.") if endpoints.count(c.ip) > 1 else c
            for c in cameras]


class Receiver:
    """One source-filtered UDP socket and one continuous FFmpeg decoder per camera."""

    width, height = 640, 360
    _ports: set[int] = set()

    def bind(self, port):
        # Reserve the number across interfaces in this process, and let bind()
        # arbitrate with other programs. Hold the socket throughout capture.
        with _port_lock:
            reserved = {feed.port for feed in _interrupted.values()}
            candidates = (port,) if port else range(18554, 18810)
            for number in candidates:
                if number in self._ports or (not port and number in reserved):
                    continue
                try:
                    self.socket.bind((self.camera.host, number))
                except OSError as exc:
                    if not port and exc.errno in (errno.EADDRINUSE, 10048):
                        continue
                    raise
                self._ports.add(number)
                return number
        raise OSError("No available GoPro UDP receiver port")

    def release_socket(self):
        with _port_lock:
            self.socket.close()
            if self.port is not None:
                self._ports.discard(self.port)

    def __init__(self, camera, port, ffmpeg, log, expected_sender=None):
        self.camera = camera
        self.port = None
        self.ended = threading.Event()
        self.lock = threading.Condition()
        self.count = 0
        self.packets = 0
        self.sender = None
        self.expected_sender = expected_sender
        self.image = None
        self.last_frame_at = None
        self.max_gap = 0.0
        self.failure = None
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self.port = self.bind(port)
            self.socket.settimeout(0.25)
            with log.open("ab") if log else nullcontext(None) as errors:
                self.proc = subprocess.Popen([
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "mpegts",
                    "-probesize", "256k", "-analyzeduration", "500000", "-i", "pipe:0",
                    "-map", "0:v:0", "-an", "-vf", f"scale={self.width}:{self.height}",
                    "-fps_mode", "passthrough", "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1",
                ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors)
        except BaseException:
            self.release_socket()
            raise
        self.threads = []
        try:
            for target in (self.feed, self.decode):
                thread = threading.Thread(target=target, daemon=True)
                thread.start()
                self.threads.append(thread)
        except BaseException:
            self.close()
            raise

    def feed(self):
        try:
            while not self.ended.is_set():
                try:
                    packet, peer = self.socket.recvfrom(65535)
                except socket.timeout:
                    continue
                if peer[0] == self.camera.ip and (self.expected_sender is None or peer == self.expected_sender):
                    self.sender = peer
                    self.packets += 1
                    self.proc.stdin.write(packet)
        except OSError as exc:
            self.failure = str(exc)
        finally:
            try:
                self.proc.stdin.close()
            except OSError:
                pass

    def decode(self):
        size = self.width * self.height * 3
        try:
            while not self.ended.is_set():
                data = self.proc.stdout.read(size)
                if len(data) != size:
                    break
                with self.lock:
                    now = time.monotonic()
                    if self.last_frame_at is not None:
                        self.max_gap = max(self.max_gap, now - self.last_frame_at)
                    self.last_frame_at = now
                    self.image = np.frombuffer(data, np.uint8).reshape(self.height, self.width, 3)
                    self.count += 1
                    self.lock.notify_all()
        finally:
            if not self.ended.is_set():
                self.failure = "FFmpeg stopped decoding"
            with self.lock:
                self.lock.notify_all()

    def snapshot(self):
        with self.lock:
            return self.count, self.image

    def close(self):
        if self.ended.is_set():
            return
        self.ended.set()
        self.release_socket()
        self.proc.kill()
        self.proc.wait(timeout=5)
        for thread in self.threads:
            thread.join(timeout=3)
        if not self.proc.stdin.closed:
            self.proc.stdin.close()
        self.proc.stdout.close()


def wait_for_video(receiver, cam, serial, cancelled):
    deadline = time.monotonic() + 15
    while receiver.snapshot()[0] < 2:
        if cancelled.is_set():
            raise InterruptedError("GoPro startup cancelled")
        if receiver.failure or time.monotonic() >= deadline:
            raise RuntimeError(f"{serial}: {receiver.failure or 'no decoded frames within 15 s'} "
                               f"({receiver.packets} packets from {cam.ip})")
        time.sleep(0.05)
    if cam.status() != 2:
        raise RuntimeError(f"{serial}: camera did not confirm active Webcam mode")


def start_attempt(resources, cam, serial, port, ffmpeg, log, cancelled):
    # GoPro's multi_webcam demo releases wired remote-control mode before Webcam start.
    cam.get("camera/control/wired_usb?p=0")
    receiver = Receiver(cam, port, ffmpeg, log)
    resources.callback(receiver.close)
    try:
        cam.get(f"webcam/start?port={receiver.port}")  # Default protocol is UDP MPEG-TS.
    except (OSError, http.client.HTTPException):
        # A lost HTTP acknowledgement can follow a successful start.
        release_camera(cam, serial, receiver)
        raise
    resources.callback(release_camera, cam, serial, receiver)
    logger.info("%s: %s -> udp://%s:%s", serial, cam.ip, cam.host, receiver.port)
    wait_for_video(receiver, cam, serial, cancelled)
    return receiver


def release_camera(cam, serial, receiver):
    # An unplugged network address may subsequently be occupied by another camera.
    try:
        if cam.identity()["serial_number"] == serial:
            cam.idle()
    except (OSError, RuntimeError, ValueError, KeyError, http.client.HTTPException):
        if receiver.sender:
            with _port_lock:
                _interrupted[serial] = InterruptedFeed(cam.host, receiver.port, receiver.sender)
        logger.warning("Could not confirm release of %s at %s", serial, cam.ip, exc_info=True)


def start_camera(resources, cam, serial, port, ffmpeg, directory=None, cancelled=None):
    cancelled = cancelled or threading.Event()
    log = directory / f"{serial}-ffmpeg.log" if directory else None
    for attempt in (1, 2):
        if cancelled.is_set():
            raise InterruptedError("GoPro startup cancelled")
        if cam.identity()["serial_number"] != serial:
            raise RuntimeError(f"{cam.ip} did not return expected serial {serial}")
        status = cam.status()
        encoding = cam.get("camera/state")["status"]["10"]
        with _port_lock:
            if status in (0, 1):
                _interrupted.pop(serial, None)
            previous = _interrupted.get(serial)
        if status == 2 and not encoding and previous and (previous.host, previous.sender[0]) == (cam.host, cam.ip):
            # The adapter may return while the camera is still sending. Prove it is
            # our former UDP flow before claiming ownership or sending any command.
            with ExitStack() as trial:
                receiver = Receiver(cam, previous.port, ffmpeg, log, expected_sender=previous.sender)
                trial.callback(receiver.close)
                wait_for_video(receiver, cam, serial, cancelled)
                trial.callback(release_camera, cam, serial, receiver)
                with _port_lock:
                    _interrupted.pop(serial, None)
                resources.enter_context(trial.pop_all())
                return receiver
        if status not in (0, 1) or encoding:
            raise RuntimeError(f"{serial} is in use. Release its recording or Webcam feed, then rescan.")
        with ExitStack() as trial:
            try:
                receiver = start_attempt(trial, cam, serial, port, ffmpeg, log, cancelled)
            except RuntimeError as exc:
                if attempt == 2:
                    raise
                logger.warning("Retrying %s after startup failure: %s", serial, exc)
            else:
                resources.enter_context(trial.pop_all())
                return receiver
        cancelled.wait(1)


class GoProCapture:
    """CaptureStream-compatible reader. Only its owner starts and releases the camera."""

    def __init__(self, camera, serial):
        self.camera = camera
        self.serial = serial
        self.resources = ExitStack()
        self.sequence = 0
        self.receiver = None

    def open(self, cancelled):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("FFmpeg was not found on the station PATH")
        self.receiver = start_camera(self.resources, self.camera, self.serial, 0, ffmpeg, cancelled=cancelled)

    def isOpened(self):
        return self.receiver is not None

    def get(self, prop):
        return {cv2.CAP_PROP_FRAME_WIDTH: Receiver.width, cv2.CAP_PROP_FRAME_HEIGHT: Receiver.height,
                cv2.CAP_PROP_FPS: 30}.get(prop, 0)

    def read(self):
        receiver = self.receiver
        with receiver.lock:
            receiver.lock.wait_for(lambda: receiver.count > self.sequence or receiver.failure, timeout=3)
            if receiver.failure or receiver.count == self.sequence:
                raise RuntimeError(receiver.failure or "No GoPro video packets decoded for three seconds. Rescan to retry.")
            self.sequence = receiver.count
            return True, receiver.image

    def release(self):
        self.resources.close()
