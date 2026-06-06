"""
worker_sidecar.py — 工作者终端注册代理（子终端）

在后台静默运行，将当前终端注册为仪表盘的工作者（🔧）。
不劫持 stdin/stdout，不干扰 opencode 的正常使用。

与 manager_sidecar.py 的区别：
  - 角色为 implementer（工作者）
  - 支持 --parent 参数链接到管理者终端
  - 可选监听仪表盘下发的命令（--listen）

用法:
    python worker_sidecar.py [--dashboard URL] [--name NAME] [--parent PARENT]
    python worker_sidecar.py --unregister --name NAME

环境变量:
    OPENCODE_DASHBOARD  仪表盘地址（默认 http://127.0.0.1:5000）
"""

import argparse
import ctypes
import os
import signal
import sys
import time

# Force UTF-8 on Windows for proper Chinese rendering
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

HEARTBEAT_INTERVAL = 10
PARENT_CHECK_INTERVAL = 2
DEFAULT_NAME_PREFIX = "worker"


def _url(dashboard: str, path: str) -> str:
    return f"{dashboard.rstrip('/')}{path}"


def _post(url: str, data: dict, timeout: float = 3):
    import httpx
    try:
        return httpx.post(url, json=data, timeout=timeout)
    except Exception:
        return None


def _log(msg: str):
    print(f"\x1b[90m[worker-sidecar] {msg}\x1b[0m", file=sys.stderr)


def _parent_alive(pid):
    if pid is None:
        return True
    import ctypes
    try:
        PROCESS_QUERY_INFORMATION = 0x0400
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return ctypes.windll.kernel32.GetLastError() != 87
    except Exception:
        return True


def register(name: str, dashboard: str, parent: str | None = None):
    data = {
        "name": name,
        "role": "implementer",
        "pid": os.getpid(),
        "cwd": os.getcwd(),
    }
    if parent:
        data["parent"] = parent
    r = _post(_url(dashboard, "/api/terminals/register"), data)
    if r and r.is_success:
        parent_info = f" (parent: {parent})" if parent else ""
        _log(f"已注册 🔧 {name}{parent_info} ({dashboard})")
    else:
        _log(f"注册失败: {r.status_code if r else '无法连接'}")


def unregister(name: str, dashboard: str):
    _post(_url(dashboard, f"/api/terminals/{name}/unregister"), {})
    _log(f"已注销 {name}")


def heartbeat(name: str, dashboard: str):
    _post(_url(dashboard, f"/api/terminals/{name}/heartbeat"), {})


def report_output(name: str, dashboard: str, lines: list[dict]):
    """向仪表盘推送输出行。"""
    _post(_url(dashboard, f"/api/terminals/{name}/output"), {"lines": lines})


def check_commands(name: str, dashboard: str) -> list[dict]:
    """拉取仪表盘下发的待处理命令。"""
    import httpx
    try:
        r = httpx.get(
            _url(dashboard, f"/api/terminals/{name}/pending-commands"),
            timeout=3,
        )
        if r.status_code == 200:
            return r.json().get("commands", [])
    except Exception:
        pass
    return []


def main():
    parser = argparse.ArgumentParser(description="工作者终端注册代理")
    parser.add_argument("--dashboard", default=None, help="仪表盘地址")
    parser.add_argument("--name", default=None, help="终端名称（默认自动生成）")
    parser.add_argument("--parent", default=None, help="父级管理者终端名称")
    parser.add_argument("--parent-pid", type=int, default=None, help="父进程 PID，父进程退出时自动注销")
    parser.add_argument(
        "--listen", action="store_true",
        help="启用命令监听模式（轮询仪表盘下发的命令并执行）",
    )
    parser.add_argument("--unregister", action="store_true", help="仅注销并退出")
    parser.add_argument("--oneshot", type=str, metavar="TEXT", help="注册后推送一行输出然后退出")
    args = parser.parse_args()

    dashboard = args.dashboard or os.environ.get(
        "OPENCODE_DASHBOARD", "http://127.0.0.1:5000"
    )

    # 自动生成名称
    name = args.name
    if not name:
        name = f"{DEFAULT_NAME_PREFIX}-{os.getpid()}"

    if args.unregister:
        unregister(name, dashboard)
        return

    parent_pid = args.parent_pid
    register(name, dashboard, parent=args.parent)

    # oneshot 模式：推送输出后直接退出
    if args.oneshot:
        report_output(name, dashboard, [
            {"text": args.oneshot, "kind": "output"},
        ])
        _log(f"已推送 oneshot 输出，准备注销")
        unregister(name, dashboard)
        return

    stop = False

    def _exit(signum, frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _exit)
    signal.signal(signal.SIGTERM, _exit)

    try:
        while not stop:
            # 心跳周期内分段休眠，以便及时响应退出信号
            for _ in range(HEARTBEAT_INTERVAL):
                if stop:
                    break
                time.sleep(1)

            if stop:
                break

            # 发送心跳
            heartbeat(name, dashboard)

            # 检查父进程是否存活
            if parent_pid and not _parent_alive(parent_pid):
                _log("父进程已终止，自动注销")
                stop = True
                break

            # 可选：拉取下发的命令
            if args.listen:
                cmds = check_commands(name, dashboard)
                for cmd in cmds:
                    cmd_type = cmd.get("type", "")
                    cmd_text = cmd.get("text", "")
                    cmd_from = cmd.get("from", "?")
                    _log(f"收到命令 [{cmd_type}] from={cmd_from}: {cmd_text[:80]}")
                    report_output(name, dashboard, [
                        {"text": f"收到命令: {cmd_text}", "kind": "system"},
                    ])
    finally:
        unregister(name, dashboard)


if __name__ == "__main__":
    main()
