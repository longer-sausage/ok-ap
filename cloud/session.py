"""One WebView2 process, controlled only through its inherited stdin/stdout."""

import hashlib
import json
import math
import queue
import subprocess
import tempfile
import threading
import time
from contextlib import suppress
from pathlib import Path

from src.core.user_data import USER_DATA

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "cloud/host/OkApCloud.csproj"
HOST_CACHE = ROOT / "cache/cloud-host"
DEFAULT_PROFILE = ROOT / USER_DATA / "cloud-browser"


def host_build_id():
    return ".".join(hashlib.sha256(source.read_bytes()).hexdigest().upper()
                    for source in (PROJECT, PROJECT.with_name("Program.cs")))


def build_host():
    identity = host_build_id()
    destination = HOST_CACHE / hashlib.sha256(identity.encode("ascii")).hexdigest()[:20]
    host = destination / "OkApCloud.exe"
    if not host.is_file():
        HOST_CACHE.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=HOST_CACHE) as tmp:
            publish = Path(tmp) / "publish"
            subprocess.run(["dotnet", "publish", str(PROJECT), "--artifacts-path", str(Path(tmp) / "build"),
                            "-c", "Release", "-o", str(publish)], check=True)
            if host_build_id() != identity:
                raise RuntimeError("编译期间云游戏宿主源码已更改，请重新启动")
            try:
                publish.rename(destination)
            except FileExistsError:
                if not host.is_file():
                    raise
    return host


class Session:
    def __init__(self, executable, profile, *, background=False):
        self.lock = threading.RLock()
        self.replies = queue.Queue()
        args = [str(executable), str(Path(profile).resolve())]
        if background:
            args.append("--background")
        self.process = subprocess.Popen(
            args, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            hello = self._reply(45)
            if hello.get("build") != host_build_id():
                raise RuntimeError("云游戏宿主与当前源码版本不一致")
            self.hwnd = hello["hwnd"]
        except BaseException:
            self.close()
            raise

    def _read(self):
        try:
            for line in self.process.stdout:
                self.replies.put(line)
        finally:
            self.replies.put(None)

    def _reply(self, timeout):
        try:
            line = self.replies.get(timeout=timeout)
        except queue.Empty as exc:
            # EOF lets the host release input even while our last reply is pending.
            try:
                self.close()
            finally:
                raise TimeoutError("云游戏窗口响应超时") from exc
        if not line:
            raise ConnectionError("云游戏窗口已关闭")
        reply = json.loads(line)
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply

    def call(self, op, *, key_deadline=None, **args):
        with self.lock:
            if self.process.stdin.closed or self.process.poll() is not None:
                raise ConnectionError("云游戏窗口已关闭")
            if key_deadline is not None:
                # A frame request may have held this pipe through the entire pulse.
                remaining_ms = math.ceil((key_deadline - time.monotonic()) * 1000)
                if remaining_ms <= 0:
                    return None
                args["maxHoldMs"] = remaining_ms
            self.process.stdin.write(json.dumps({"op": op, "args": args}).encode() + b"\n")
            self.process.stdin.flush()
            return self._reply(12)["value"]

    def close(self):
        with self.lock:
            if not self.process.stdin.closed:
                with suppress(OSError):
                    self.process.stdin.close()  # EOF releases held inputs and closes WebView2.
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.reader.join(timeout=1)
            self.process.stdout.close()
