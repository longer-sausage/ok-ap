"""One WebView2 process, controlled only through its inherited stdin/stdout."""

import json
import queue
import subprocess
import threading
from contextlib import suppress
from pathlib import Path

from src.core.user_data import USER_DATA

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "cloud/host/OkApCloud.csproj"
HOST = ROOT / "cache/cloud-host/OkApCloud.exe"
DEFAULT_PROFILE = ROOT / USER_DATA / "cloud-browser"


def build_host():
    if not HOST.exists() or any(p.stat().st_mtime > HOST.stat().st_mtime for p in
                                (PROJECT, PROJECT.with_name("Program.cs"))):
        subprocess.run(["dotnet", "publish", str(PROJECT), "-c", "Release", "-o", str(HOST.parent)], check=True)
    return HOST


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
            self.hwnd = self._reply(45)["hwnd"]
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

    def call(self, op, **args):
        with self.lock:
            if self.process.stdin.closed or self.process.poll() is not None:
                raise ConnectionError("云游戏窗口已关闭")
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
