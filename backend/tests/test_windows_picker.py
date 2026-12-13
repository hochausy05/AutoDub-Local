from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from app import windows_picker
from app.windows_picker import WindowsPickerError, run_windows_picker


class FakePickerProcess:
    def __init__(self, nonce: str, *, timeout: bool = False):
        self.returncode = 0
        self.nonce = nonce
        self.timeout = timeout
        self.killed = False
        self.communicate_count = 0

    def communicate(self, _input: str | None = None, timeout: int | None = None):
        self.communicate_count += 1
        if self.timeout and self.communicate_count == 1:
            raise subprocess.TimeoutExpired("powershell.exe", timeout)
        return json.dumps({"nonce": self.nonce, "cancelled": True}), ""

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


class WindowsPickerLauncherTests(unittest.TestCase):
    def setUp(self):
        if windows_picker._picker_lock.locked():
            self.fail("picker test lock leaked from previous case")

    def test_valid_sta_child_returns_nonce_bound_cancel(self):
        with tempfile.TemporaryDirectory() as temporary:
            helper = Path(temporary) / "picker.ps1"
            helper.write_text("", encoding="utf-8")
            request = {"nonce": "a" * 64, "purpose": "render_output", "project_id": "project"}
            process = FakePickerProcess(request["nonce"])
            with patch("app.windows_picker.subprocess.Popen", return_value=process) as popen:
                result = run_windows_picker(helper, request)
            self.assertEqual(result["cancelled"], True)
            self.assertIn("-STA", popen.call_args.args[0])
            self.assertEqual(process.communicate_count, 1)

    def test_second_click_is_rejected_while_picker_is_open(self):
        with tempfile.TemporaryDirectory() as temporary:
            helper = Path(temporary) / "picker.ps1"
            helper.write_text("", encoding="utf-8")
            windows_picker._picker_lock.acquire()
            try:
                with patch("app.windows_picker.subprocess.Popen") as popen:
                    with self.assertRaisesRegex(WindowsPickerError, "picker_already_open"):
                        run_windows_picker(helper, {"nonce": "b" * 64})
                popen.assert_not_called()
            finally:
                windows_picker._picker_lock.release()

    def test_timeout_kills_and_reaps_picker_process(self):
        with tempfile.TemporaryDirectory() as temporary:
            helper = Path(temporary) / "picker.ps1"
            helper.write_text("", encoding="utf-8")
            process = FakePickerProcess("c" * 64, timeout=True)
            with patch("app.windows_picker.subprocess.Popen", return_value=process):
                with self.assertRaisesRegex(WindowsPickerError, "picker_timeout"):
                    run_windows_picker(helper, {"nonce": "c" * 64}, timeout_seconds=1)
            self.assertTrue(process.killed)
            self.assertEqual(process.communicate_count, 2)
            self.assertFalse(windows_picker._picker_lock.locked())


if __name__ == "__main__":
    unittest.main()
