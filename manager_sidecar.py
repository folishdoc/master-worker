"""
manager_sidecar.py — 轻量级管理者注册代理

在后台静默运行，将当前终端注册为仪表盘的管理者（👑）。
支持 --parent-pid：当父进程死亡时自动注销。

用法:
    python manager_sidecar.py [--dashboard URL] [--name NAME] [--parent-pid PID]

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
DEFAULT_NAME = "mgr-manager"
PARENT_CHECK_INTERVAL = 2  # 每 N 秒检查父进程是否存活


def _url(dashboard: str, path: str) -> str:
    return f"{dashboard.rstrip('/')}{path}"


def _post(url: str, data: dict, timeout: float = 3):
    import httpx

    try:
        return httpx.post(url, json=data, timeout=timeout)
    except Exception:
        return None


def _log(msg: str):
    print(f"\x1b[90m[sidecar] {msg}\x1b[0m", file=sys.stderr)


def _parent_alive(pid: int | None) -> bool:
    """检查父进程是否存活（Windows 下使用 kernel32.OpenProcess）。"""
    if pid is None:
        return True
    try:
        PROCESS_QUERY_INFORMATION = 0x0400
        handle = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_INFORMATION, False, pid
        )
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        # ERROR_INVALID_PARAMETER (87) = 进程不存在
        return ctypes.windll.kernel32.GetLastError() != 87
    except Exception:
        return True  # 无法判断时默认存活，避免误杀


def register(name: str, dashboard: str):
    data = {
        "name": name,
        "role": "manager",
        "pid": os.getpid(),
        "cwd": os.getcwd(),
    }
    r = _post(_url(dashboard, "/api/terminals/register"), data)
    if r and r.is_success:
        _log(f"已注册 👑 {name} ({dashboard})")
    else:
        _log(f"注册失败: {r.status_code if r else '无法连接'}")


def unregister(name: str, dashboard: str):
    _post(_url(dashboard, f"/api/terminals/{name}/unregister"), {})
    _log(f"已注销 {name}")


def heartbeat(name: str, dashboard: str):
    _post(_url(dashboard, f"/api/terminals/{name}/heartbeat"), {})


def main():
    parser = argparse.ArgumentParser(description="管理者注册代理")
    parser.add_argument("--dashboard", default=None, help="仪表盘地址")
    parser.add_argument("--name", default=DEFAULT_NAME, help="终端名称")
    parser.add_argument("--parent-pid", type=int, default=None, help="父进程 PID，父进程死亡时自动注销")
    parser.add_argument("--unregister", action="store_true", help="仅注销并退出")
    args = parser.parse_args()

    dashboard = args.dashboard or os.environ.get(
        "OPENCODE_DASHBOARD", "http://127.0.0.1:5000"
    )
    name = args.name
    parent_pid = args.parent_pid

    if args.unregister:
        unregister(name, dashboard)
        return

    register(name, dashboard)

    stop = False

    def _exit(signum, frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _exit)
    signal.signal(signal.SIGTERM, _exit)

    try:
        while not stop:
            for _ in range(HEARTBEAT_INTERVAL):
                if stop:
                    break
                time.sleep(1)
                # 每隔 PARENT_CHECK_INTERVAL 秒检查一次父进程
                if parent_pid and _ % PARENT_CHECK_INTERVAL == 0:
                    if not _parent_alive(parent_pid):
                        _log("父进程已终止，自动注销")
                        stop = True
                        break
            if not stop:
                heartbeat(name, dashboard)
    finally:
        unregister(name, dashboard)


if __name__ == "__main__":
    main()
