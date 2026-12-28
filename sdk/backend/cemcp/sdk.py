"""The connection to the SDK: its service program, its long jobs, and its part inside the running editor."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from .paths import SDK_HOME
from .runtime import full_env


class SdkError(RuntimeError):
    pass


def _command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--home", str(SDK_HOME), "serve"]
    return [sys.executable, "-X", "utf8", "-m", "blrsdk", "--home", str(SDK_HOME), "serve"]


class Service:
    """One process of the SDK service. It answers one request at a time."""

    def __init__(self) -> None:
        self.lock, self.process, self.last = threading.Lock(), None, 0

    def call(self, method: str, params: dict | None = None, log=None):
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                self.process = subprocess.Popen(
                    _command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    cwd=Path(__file__).resolve().parent.parent, env=full_env(), encoding="utf-8",
                    creationflags=subprocess.CREATE_NO_WINDOW)
            self.last += 1
            self.process.stdin.write(json.dumps({"id": self.last, "method": method, "params": params or {}}) + "\n")
            self.process.stdin.flush()
            for line in self.process.stdout:
                answer = json.loads(line)
                if answer.get("id") != self.last:
                    continue
                if "log" in answer:
                    if log:
                        log(answer["log"])
                elif "error" in answer:
                    raise SdkError(answer["error"])
                else:
                    return answer["result"]
            raise SdkError("the SDK service stopped")

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.kill()


SHARED = Service()


class Job:
    """A long command in a service process of its own. The client reads its progress with job_status."""

    def __init__(self, name: str, method: str, params: dict, then=None) -> None:
        self.name, self.started, self.lines, self.result = name, time.time(), [], None
        self.service, self.stopped = Service(), False
        self.thread = threading.Thread(target=self._run, args=(method, params, then), daemon=True)
        self.thread.start()

    def _run(self, method: str, params: dict, then) -> None:
        try:
            out = self.service.call(method, params, self.lines.append)
            if then:
                out = then(out) or out
            self.result = {"ok": True, "result": out}
        except Exception as ex:  # job_status gives the error to the client
            self.result = {"ok": False, "error": "stopped" if self.stopped else str(ex), "log_tail": self.lines[-20:]}
        finally:
            self.service.stop()

    def stop(self) -> None:
        self.stopped = True
        self.service.stop()

    def report(self, wait_s: float) -> dict:
        self.thread.join(max(0.0, wait_s))
        seconds = round(time.time() - self.started)
        if self.result is None:
            return {"job": self.name, "running": True, "elapsed_s": seconds, "progress": self.lines[-3:],
                    "next": "call job_status until running is false"}
        return {"job": self.name, "running": False, **self.result}


def editor_call(pid: int, method: str, timeout_s: float = 60, **params) -> str:
    """A command for the SDK inside the editor process."""
    out: dict = {}

    def talk():
        try:
            with open(rf"\\.\pipe\BlrSdk-{pid}", "r+b", buffering=0) as pipe:
                pipe.write((json.dumps({"method": method, "params": params}) + "\n").encode())
                data = b""
                while not data.endswith(b"\n"):
                    part = pipe.read(65536)
                    if not part:
                        break
                    data += part
                out.update(json.loads(data))
        except (OSError, ValueError) as ex:
            out["error"] = f"the SDK in the editor does not answer: {ex}"

    thread = threading.Thread(target=talk, daemon=True)
    thread.start()
    thread.join(timeout_s)
    if not out:
        raise SdkError(f"the editor did not answer {method} within {timeout_s:.0f} s; look at report_dialogs")
    if "error" in out:
        raise SdkError(out["error"])
    return out["result"]


def editor_has_sdk(pid: int) -> bool:
    return f"BlrSdk-{pid}" in os.listdir(r"\\.\pipe")
