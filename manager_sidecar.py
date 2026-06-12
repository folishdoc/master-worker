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
import os
import signal
import sys
import time
from _sidecar_common import force_utf8, url, post, parent_alive, register, unregister, heartbeat

force_utf8()

HEARTBEAT_INTERVAL = 10
DEFAULT_NAME = "mgr-manager"
PARENT_CHECK_INTERVAL = 2  # 每 N 秒检查父进程是否存活



def _log(msg: str):
    print(f"\x1b[90m[sidecar] {msg}\x1b[0m", file=sys.stderr)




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
        _log(f"已注销 {name}")
        return

    if register(name, dashboard, role='manager'):
        _log(f"已注册 👑 {name} ({dashboard})")
    else:
        _log(f"注册失败: 无法连接")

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
                    if not parent_alive(parent_pid):
                        _log("父进程已终止，自动注销")
                        stop = True
                        break
            if not stop:
                heartbeat(name, dashboard)
    finally:
        unregister(name, dashboard)
        _log(f"已注销 {name}")


if __name__ == "__main__":
    main()
