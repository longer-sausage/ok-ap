"""Use the stock agent. Reserve window-changing commands for the selected device."""

import threading
from pathlib import Path

import psutil
from ok.child_session import win_api
from ok.child_session.protocol import AgentError

TARGETS = {"msedge.exe", "azurpromilia.exe", "azurpromiliajp.exe"}


def process_list(session):
    names = []
    complete = True
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info["name"] or "").lower()
            if name and name not in TARGETS:
                continue
            owner = win_api.process_session_id(proc.info["pid"])
            if owner is None or (owner == session and not name):
                if proc.is_running():
                    complete = False
            elif owner == session:
                names.append(name)
        except psutil.NoSuchProcess:
            continue
        except (OSError, psutil.Error):
            complete = False
    return {"complete": complete, "processes": names}


def project_agent(pid, project_dir):
    """Match the agent that OK started for this project and this Windows user."""
    try:
        proc = psutil.Process(pid)
        args = proc.cmdline()
        root = Path(project_dir).resolve()
        script = root / "src" / "interaction" / "child_session_agent.py"
        idx = args.index("--project")
        return (
            proc.username().casefold() == psutil.Process().username().casefold()
            and Path(args[idx + 1]).resolve() == root
            and any(Path(arg) == script for arg in args[1:idx])
        )
    except (OSError, ValueError, IndexError, psutil.Error):
        return False


class Lease:
    def __init__(self, client):
        self.client = client
        self.transition = threading.RLock()
        self.identity = None
        self.active = False
        self.original = client.request
        self.owned = "request" in vars(client)

        def guarded(cmd, **kwargs):
            if cmd not in ("launch", "configure", "kill_game", "close_windows"):
                return self.original(cmd, **kwargs)
            with self.transition:
                if self.active:
                    raise AgentError("子会话已由云游戏独占")
                return self.original(cmd, **kwargs)

        self.guarded = guarded

    def acquire(self):
        with self.transition:
            if self.active or self.client.request != self.original:
                raise AgentError("代理调用接口已变更")
            self.active = True
            self.client.request = self.guarded

    def release(self):
        with self.transition:
            self.active = False
            if self.client.request is self.guarded:
                if self.owned:
                    self.client.request = self.original
                else:
                    del self.client.request

    def agent_info(self):
        return self.client.agent_info()

    def bind(self):
        reply = self.original("ping")[0]
        info = self.agent_info() or {}
        session = reply.get("session")
        if (
            not reply.get("ok")
            or not session
            or session == win_api.current_session_id()
            or session != win_api.child_session_id()
            or session != info.get("session")
            or not info.get("pid")
            or not info.get("port")
            or win_api.process_session_id(info["pid"]) != session
            or not project_agent(info["pid"], self.client.project_dir)
        ):
            raise AgentError("无法确认专用子会话及代理身份，已取消连接")
        self.identity = (session, info["pid"], info["port"])

    def check(self):
        if not self.active or self.identity is None or self.client.request is not self.guarded:
            raise AgentError("子会话已释放或代理接口已变更")
        info = self.agent_info() or {}
        if self.identity != (info.get("session"), info.get("pid"), info.get("port")):
            raise AgentError("代理已更换，请重新连接")

        return self.identity[0]

    def call(self, cmd, **kwargs):
        with self.transition:
            session = self.check()
            if cmd == "process_list":
                return process_list(session)
            if cmd in ("configure", "kill_game", "launch"):
                if win_api.child_session_id() != session:
                    raise AgentError("子会话已更换")
                if cmd == "launch" and Path(kwargs["path"]).name.lower() != "msedge.exe":
                    raise AgentError("只允许启动 Edge")
            return self.original(cmd, **kwargs)[0]

    def try_call(self, cmd, **kwargs):
        try:
            return self.call(cmd, **kwargs)
        except AgentError:
            return None

    def frame(self):
        self.check()
        return self.client.frame()
