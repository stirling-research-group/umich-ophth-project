"""OpenPose readiness reports the real installation state without running inference."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import openpose_runner as runner_module
from openpose_runner import OpenPoseRunner, OpenPoseRunnerError


def wsl_exit(code: int):
    return subprocess.CompletedProcess(["wsl.exe"], code, stdout="")


class OpenPoseReadinessTests(unittest.TestCase):
    def status(self, backend: str, **patches):
        with patch.dict(os.environ, {"OPENPOSE_BACKEND": backend}):
            with patch.multiple(runner_module, **patches) if patches else patch.object(runner_module, "VIEWS", runner_module.VIEWS):
                return OpenPoseRunner().backend_status()

    def test_unknown_backend_is_not_configured(self):
        status = self.status("gpu")
        self.assertEqual((status["state"], status["ready"]), ("not_configured", False))

    def test_cpu_requires_executable_and_body25_model(self):
        with tempfile.TemporaryDirectory() as root:
            exe, model = Path(root) / "OpenPoseDemo.exe", Path(root) / "pose_iter_584000.caffemodel"
            for present, expected in (((), "not_configured"), ((exe,), "not_configured"), ((model,), "not_configured"), ((exe, model), "ready")):
                for path in (exe, model):
                    path.unlink(missing_ok=True)
                for path in present:
                    path.write_bytes(b"x")
                with self.subTest(present=[path.name for path in present]):
                    status = self.status("cpu", CPU_OPENPOSE_EXE=exe, CPU_BODY25_MODEL=model)
                    self.assertEqual(status["state"], expected)
                    self.assertEqual(status["ready"], expected == "ready")
                    if expected != "ready":
                        self.assertIn("not found", status["error"])

    def test_wsl_checks_executable_and_model_inside_the_distribution(self):
        cases = (
            (wsl_exit(0), "ready", None),
            (wsl_exit(3), "not_configured", "openpose.bin"),
            (wsl_exit(4), "not_configured", "BODY_25"),
            (wsl_exit(1), "unavailable", "WSL is unavailable"),
            (OSError("wsl.exe missing"), "unavailable", "WSL is unavailable"),
            (subprocess.TimeoutExpired("wsl.exe", 20), "unavailable", "WSL is unavailable"),
        )
        for outcome, state, message in cases:
            with self.subTest(state=state, outcome=outcome), \
                 patch.dict(os.environ, {"OPENPOSE_BACKEND": "wsl"}), \
                 patch.object(runner_module.subprocess, "run", side_effect=[outcome] if isinstance(outcome, Exception) else None,
                              return_value=None if isinstance(outcome, Exception) else outcome) as run:
                status = OpenPoseRunner().backend_status()
                self.assertEqual((status["state"], status["ready"]), (state, state == "ready"))
                if message:
                    self.assertIn(message, status["error"])
                command = run.call_args.args[0][-1]
                self.assertIn(f"test -x {runner_module.WSL_OPENPOSE_EXE}", command)
                self.assertIn(f"test -f {runner_module.WSL_BODY25_MODEL}", command)

    def test_wsl_running_without_openpose_is_not_ready(self):
        """Regression: WSL starting is not enough; the configured build must exist."""
        with patch.dict(os.environ, {"OPENPOSE_BACKEND": "wsl"}), \
             patch.object(runner_module.subprocess, "run", return_value=wsl_exit(3)):
            self.assertFalse(OpenPoseRunner().backend_status()["ready"])

    def test_checked_paths_match_the_wrapper_scripts(self):
        cpu = runner_module.OPENPOSE_SCRIPTS["cpu"].read_text(encoding="utf-8")
        wsl = runner_module.OPENPOSE_SCRIPTS["wsl"].read_text(encoding="utf-8")
        self.assertIn(r'"openpose\bin\OpenPoseDemo.exe"', cpu)
        self.assertIn(r'"pose\body_25\pose_iter_584000.caffemodel"', cpu)
        self.assertEqual(runner_module.CPU_OPENPOSE_EXE.parent.parent.parent, runner_module.OPENPOSE_SCRIPTS["cpu"].parent)
        self.assertIn(f'$OpenPoseExeLinux = "{runner_module.WSL_OPENPOSE_EXE}"', wsl)
        self.assertIn('$ModelFolderLinux = "~/openpose/models/"', wsl)
        self.assertEqual(runner_module.WSL_BODY25_MODEL, "~/openpose/models/pose/body_25/pose_iter_584000.caffemodel")

    def test_analysis_refuses_to_start_when_not_ready(self):
        not_ready = {"backend": "wsl", "state": "not_configured", "ready": False, "error": "WSL OpenPose is not installed."}
        with patch.object(OpenPoseRunner, "backend_status", return_value=not_ready), \
             self.assertRaises(OpenPoseRunnerError) as raised:
            OpenPoseRunner().start("any-session")
        self.assertEqual((raised.exception.status_code, raised.exception.detail), (503, "WSL OpenPose is not installed."))


if __name__ == "__main__":
    unittest.main()
