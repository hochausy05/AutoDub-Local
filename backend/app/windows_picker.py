"""Single-process Windows native picker launcher."""

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any


_picker_lock = threading.Lock()


class WindowsPickerError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def run_windows_picker(helper_path: Path, request: dict[str, Any], *, timeout_seconds: int = 180) -> dict[str, Any]:
    """Run exactly one interactive STA picker and validate its nonce envelope."""
    if os.name != "nt" or not helper_path.is_file():
        raise WindowsPickerError("picker_unavailable")
    if not _picker_lock.acquire(blocking=False):
        raise WindowsPickerError("picker_already_open")
    process: subprocess.Popen[str] | None = None
    try:
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        try:
            process = subprocess.Popen(
                [str(powershell), "-NoLogo", "-NoProfile", "-STA", "-File", str(helper_path)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            stdout, stderr = process.communicate(json.dumps(request), timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            if process is not None:
                process.kill()
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            raise WindowsPickerError("picker_timeout") from exc
        except OSError as exc:
            raise WindowsPickerError("picker_unavailable") from exc
        if process.returncode != 0:
            code = "picker_foreground_denied" if "picker_foreground_denied" in (stderr or "") else "picker_failed"
            raise WindowsPickerError(code)
        try:
            response = json.loads(stdout)
        except (json.JSONDecodeError, TypeError) as exc:
            raise WindowsPickerError("picker_protocol_invalid") from exc
        if not isinstance(response, dict) or response.get("nonce") != request.get("nonce"):
            raise WindowsPickerError("picker_protocol_invalid")
        return response
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        _picker_lock.release()
