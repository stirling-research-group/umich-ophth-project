import io
import json
import socket
import tempfile
import time
import unittest
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import gopro_usb
import session_manager
import station_cameras as station
from test_station_cameras import FakeCapture, FakeWriter


A = "C3535424690388"
B = "C3535424693056"
SIDE = "gopro-usb:" + A
REAR = "gopro-usb:" + B
ORIGINAL_GET = gopro_usb.Camera.get


class UsbRouteTests(unittest.TestCase):
    def test_adapter_waiting_for_dhcp_does_not_mask_healthy_route(self):
        rows = [
            {"adapter": "A", "index": 19, "mac": "mac-a", "ips": []},
            {"adapter": "B", "index": 11, "mac": "mac-b",
             "ips": [{"IPAddress": "172.20.156.52", "PrefixLength": 24}]},
        ]
        with patch.object(gopro_usb.subprocess, "check_output", return_value=json.dumps(rows)):
            waiting, healthy = gopro_usb.discover()
        with self.assertRaisesRegex(ValueError, "IPv4 subnet"):
            waiting.identity()
        self.assertEqual(healthy.ip, "172.20.156.51")
        self.assertIsNone(healthy.route_error)


class UsbStationTests(unittest.TestCase):
    def setUp(self):
        self.a = gopro_usb.Camera("Ethernet 3", 19, "mac-a", "172.23.188.56", "172.23.188.51")
        self.b = gopro_usb.Camera("Ethernet 2", 11, "mac-b", "172.20.156.52", "172.20.156.51")
        self.adapters = [self.a, self.b]
        self.enterContext(patch.object(gopro_usb, "discover", side_effect=lambda: self.adapters))
        self.enterContext(patch.object(gopro_usb.Camera, "get", autospec=True, side_effect=self.info))
        self.dshow = [
            station.CameraDevice("dshow:brio", "Brio", 0),
            station.CameraDevice("dshow:virtual", "GoPro Webcam", 1, moniker_fallback=station.GOPRO_WEBCAM_MONIKER),
            station.CameraDevice("dshow:obs", "OBS Virtual Camera", 2),
        ]
        self.enterContext(patch.object(station, "enumerate_directshow_devices", return_value=self.dshow))

    def info(self, camera, path):
        self.assertEqual(path, "camera/info")
        return {"serial_number": A if camera.ip == self.a.ip else B,
                "model_name": "HERO13 Black", "firmware_version": "test"}

    def test_combined_inventory_preserves_indices_and_filters_only_known_virtual_device(self):
        devices = station.discover_station_devices()
        self.assertEqual([d.id for d in devices], ["dshow:brio", "dshow:obs", SIDE, REAR])
        self.assertEqual(devices[1].backend_index, 2)
        self.assertEqual(devices[2].usb, self.a)
        self.assertIsNone(devices[2].backend_index)
        self.adapters.clear()
        self.assertEqual(station.discover_station_devices(), self.dshow)

    def test_unreachable_camera_cannot_be_assigned_and_other_camera_is_discoverable(self):
        def identify(camera):
            if camera == self.a:
                raise TimeoutError("camera info timed out")
            return self.info(camera, "camera/info")
        with patch.object(gopro_usb.Camera, "identity", autospec=True, side_effect=identify):
            manager = self.manager()
            unavailable = next(r for r in manager.get_cameras() if r["availability"] == "unavailable")
            self.assertIn("timed out", unavailable["source_error"])
            with self.assertRaises(KeyError):
                manager.set_assignments(unavailable["id"], REAR)
            self.assertIn(REAR, [r["id"] for r in manager.get_cameras()])

    def manager(self):
        config = {"side_camera_id": None, "rear_camera_id": None}
        self.enterContext(patch.object(station, "load_config", return_value=config))
        self.enterContext(patch.object(station, "save_config", side_effect=lambda c: c))
        manager = station.StationCameraManager(capture_factory=lambda _: FakeCapture())
        manager.start()
        self.addCleanup(manager.shutdown)
        return manager

    def test_rescan_reconnect_and_recording_use_configured_serials(self):
        manager = self.manager()
        manager.set_assignments(SIDE, REAR)
        side = manager.attach_preview(SIDE)
        rear = manager.attach_preview(REAR)
        self.assertIsNot(side, rear)
        self.adapters = [self.b, replace(self.a, index=49, mac="new", adapter="Ethernet 9")]
        manager.rescan()
        self.assertIs(manager.stream_for(SIDE), side)
        self.adapters.pop()
        rows = {r["id"]: r for r in manager.rescan()}
        self.assertFalse(rows[SIDE]["connected"])
        self.assertIs(manager.stream_for(REAR), rear)
        self.assertTrue(rear.is_running)
        self.adapters.append(replace(self.a, host="172.23.188.58"))
        manager.rescan()
        restored = manager.stream_for(SIDE)
        self.assertIsNotNone(restored.wait_for_frame(timeout=2))
        self.assertEqual(restored.device.usb.host, "172.23.188.58")
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(session_manager, "station_camera_manager", manager), \
             patch.object(session_manager, "SESSIONS_DIR", Path(directory)), \
             patch.object(session_manager.cv2, "VideoWriter", side_effect=lambda *_: FakeWriter()):
            recorder = session_manager.SessionManager()
            recorder.start("test", "GoPro recording")
            time.sleep(.05)
            stopped = recorder.stop()
            self.assertEqual(stopped["metadata"]["selected_cameras"], {"side": SIDE, "rear": REAR})
            self.assertIs(manager.stream_for(SIDE), restored)
            self.assertIs(manager.stream_for(REAR), rear)

    def test_bound_control_and_serial_validation(self):
        with patch.object(gopro_usb.http.client, "HTTPConnection") as factory:
            response = factory.return_value.getresponse.return_value
            response.status, response.read.return_value = 200, b'{"status":0}'
            # Bypass the camera/info stub installed for inventory tests.
            with patch.object(gopro_usb.Camera, "get", ORIGINAL_GET):
                self.assertEqual(self.a.status(), 0)
            self.assertEqual(factory.call_args.kwargs["source_address"], (self.a.host, 0))
            self.assertEqual(factory.call_args.args[:2], (self.a.ip, 8080))
        with patch.object(gopro_usb.Camera, "get", return_value=self.info(self.b, "camera/info")):
            with self.assertRaisesRegex(ValueError, "serial"):
                self.a.identity()

    def test_decoder_ports_and_cleanup(self):
        def process(*args, **kwargs):
            return Mock(stdin=io.BytesIO(), stdout=io.BytesIO())
        cam = replace(self.a, host="127.0.0.1")
        with patch.object(gopro_usb.subprocess, "Popen", side_effect=process), ExitStack() as stack:
            receivers = []
            for _ in range(2):
                r = gopro_usb.Receiver(cam, 0, "ffmpeg", None)
                stack.callback(r.close)
                receivers.append(r)
            self.assertNotEqual(receivers[0].port, receivers[1].port)
        for r in receivers:
            r.proc.kill.assert_called_once()
            self.assertFalse(any(t.is_alive() for t in r.threads))
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.bind((cam.host, r.port))

    def test_busy_camera_and_failed_decoder_start(self):
        cam = Mock()
        cam.identity.return_value = {"serial_number": A}
        cam.status.return_value = 2
        cam.get.return_value = {"status": {"10": 0}}
        with ExitStack() as stack, self.assertRaisesRegex(RuntimeError, "in use"):
            gopro_usb.start_camera(stack, cam, A, 0, "ffmpeg")
        cam.get.assert_called_once_with("camera/state")
        cam.idle.assert_not_called()
        cam.status.return_value = 0
        cam.get.return_value = {"status": {"10": 0}}
        receiver = Mock(failure="decoder exited", port=18000)
        receiver.snapshot.return_value = (0, None)
        with ExitStack() as stack, patch.object(gopro_usb, "Receiver", return_value=receiver), \
             self.assertRaisesRegex(RuntimeError, "decoder exited"):
            gopro_usb.start_camera(stack, cam, A, 0, "ffmpeg")
        self.assertEqual(receiver.close.call_count, 2)
        self.assertEqual(cam.idle.call_count, 2)

    def test_interrupted_feed_requires_frames_from_original_udp_endpoints(self):
        cam = Mock(host=self.a.host, ip=self.a.ip)
        cam.identity.return_value = {"serial_number": A}
        cam.status.return_value = 2
        cam.get.return_value = {"status": {"10": 0}}
        receiver = Mock(port=18554, sender=(self.a.ip, 40001))
        cam.idle.side_effect = TimeoutError("USB link down")
        with patch.dict(gopro_usb._interrupted, clear=True):
            gopro_usb.release_camera(cam, A, receiver)
            cam.idle.reset_mock(side_effect=True)
            with patch.object(gopro_usb, "Receiver", return_value=receiver) as make_receiver:
                receiver.snapshot.return_value = (0, None)
                receiver.failure = "no matching flow"
                with ExitStack() as stack, self.assertRaisesRegex(RuntimeError, "no matching flow"):
                    gopro_usb.start_camera(stack, cam, A, 0, "ffmpeg")
                cam.idle.assert_not_called()
                receiver.failure = None
                receiver.snapshot.return_value = (2, object())
                with ExitStack() as stack:
                    self.assertIs(gopro_usb.start_camera(stack, cam, A, 0, "ffmpeg"), receiver)
                    make_receiver.assert_called_with(cam, 18554, "ffmpeg", None, expected_sender=receiver.sender)
                    self.assertNotIn(A, gopro_usb._interrupted)
                cam.idle.assert_called_once()
                self.assertTrue(all(c.args == ("camera/state",) for c in cam.get.call_args_list))

    def test_start_failure_only_retries_affected_serial(self):
        manager = self.manager()
        def open_capture(device):
            if device.id == SIDE:
                raise RuntimeError("Decoder could not start")
            return FakeCapture()
        manager._capture_factory = open_capture
        manager.set_assignments(SIDE, REAR)
        rear = manager.attach_preview(REAR)
        side = manager.stream_for(SIDE)
        side.wait_for_frame(timeout=1)
        rows = {row["id"]: row for row in manager.get_cameras()}
        self.assertFalse(rows[SIDE]["connected"])
        self.assertIn("Decoder", rows[SIDE]["source_error"])
        manager.rescan()
        self.assertIs(manager.stream_for(REAR), rear)
        self.assertIsNot(manager.stream_for(SIDE), side)
        self.assertTrue(rear.is_running)
