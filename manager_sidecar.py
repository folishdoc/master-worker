"""
manager_sidecar.py — 轻量级管理者注册代理

在后台静默运行，将当前终端注册为仪表盘的管理者（👑）。
不劫持 stdin/stdout，不干扰 opencode 的正常使用。

用法:
    python manager_sidecar.py [--dashboard URL] [--name NAME]

环境变量:
    OPENCODE_DASHBOARD  仪表盘地址（默认 http://127.0.0.1:5000）
"""

import argparse
import httpx
import os
import signal
import sys
import time

HEARTBEAT_INTERVAL = 10
DEFAULT_NAME = "mgr-manager"


def _url(dashboard: str, path: str) -> str:
    return f"{dashboard.rstrip('/')}{path}"


def _post(url: str, data: dict, timeout: float = 3):
    try:
        return httpx.post(url, json=data, timeout=timeout)
    except Exception:
        return None


def _log(msg: str):
    print(f"\x1b[90m[sidecar] {msg}\x1b[0m", file=sys.stderr)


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
    parser.add_argument("--unregister", action="store_true", help="仅注销并退出")
    args = parser.parse_args()

    dashboard = args.dashboard or os.environ.get(
        "OPENCODE_DASHBOARD", "http://127.0.0.1:5000"
    )
    name = args.name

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
            if not stop:
                heartbeat(name, dashboard)
    finally:
        unregister(name, dashboard)


if __name__ == "__main__":
    main()
