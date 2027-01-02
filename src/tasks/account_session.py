"""任务当前的区服、账号及家园终端归属。"""

from src.account.store import account_key
from src.home.terminal import HomeTerminal


def server_account_key(task) -> str:
    window = getattr(task.executor.device_manager, "hwnd_window", None)
    exe = str(getattr(window, "exe_full_path", "")).lower()
    server = "jp" if exe.endswith("azurpromiliajp.exe") else "cn"
    return f"{server}:{account_key(task.current_account_id)}"


def check_terminal_account(task, terminal):
    if account_key(task.current_account_id) != terminal.account:
        raise RuntimeError(task.tr("请核对账号与家园终端的归属。"))


def task_terminal(task, terminal=None):
    if terminal is None:
        ctx = vars(task).get("queue_context")
        terminal = ctx.host.home_terminal if ctx else HomeTerminal(account_key(task.current_account_id))
    check_terminal_account(task, terminal)
    return terminal
