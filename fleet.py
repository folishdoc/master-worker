#!/usr/bin/env python3
"""opencode fleet manager — spawn and manage multiple `opencode serve` workers.

P1 scope: lifecycle only. No task dispatching yet (that's P2).
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Optional

import httpx

BASE = pathlib.Path(__file__).resolve().parent
REGISTRY = BASE / "registry.json"
LOGS = BASE / "logs"

DEFAULT_PORT_FROM = 4097
DEFAULT_CWD = pathlib.Path(".")
PASSWORD_ENV = "OPENCODE_FLEET_PASSWORD"
SERVER_PASSWORD_ENV = "OPENCODE_SERVER_PASSWORD"
SERVER_USERNAME = "opencode"

HEALTH_TIMEOUT_S = 30.0
HEALTH_POLL_S = 1.0
HEALTH_CHECK_TIMEOUT_S = 3.0
GRACEFUL_STOP_TIMEOUT_S = 5.0
PORT_PROBE_COUNT = 20

IS_WINDOWS = os.name == "nt"
VERSION = "2.0.0"
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0
DETACHED_PROCESS = 0x00000008 if IS_WINDOWS else 0
DASHBOARD_URL_ENV = "OPENCODE_DASHBOARD"

NAMES = [
    "alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta",
    "iota", "kappa", "lambda", "mu", "nu", "xi", "omicron", "pi", "rho",
    "sigma", "tau", "upsilon", "phi", "chi", "psi", "omega",
]

# ----------------------------------------------------------------------------
# registry
# ----------------------------------------------------------------------------

def load_registry() -> dict:
    if not REGISTRY.exists():
        return {"version": 1, "workers": {}}
    try:
        with REGISTRY.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or "workers" not in data:
            raise ValueError("malformed registry")
        return data
    except (json.JSONDecodeError, OSError, ValueError) as e:
        backup = REGISTRY.with_suffix(".json.bak")
        try:
            REGISTRY.replace(backup)
            print(f"warn: registry was corrupt ({e}); backed up to {backup.name}", file=sys.stderr)
        except OSError:
            pass
        return {"version": 1, "workers": {}}


def save_registry(reg: dict) -> None:
    tmp = REGISTRY.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(reg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, REGISTRY)


# ----------------------------------------------------------------------------
# name / port allocation
# ----------------------------------------------------------------------------

def next_free_name(reg: dict) -> str:
    used = set(reg["workers"].keys())
    for n in NAMES:
        if n not in used:
            return n
    raise RuntimeError(f"no free worker names (max {len(NAMES)}; clean up first)")


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        try:
            s.connect((host, port))
            return True
        except (ConnectionRefusedError, socket.timeout, OSError):
            return False


def next_free_port(reg: dict, port_from: int) -> int:
    used = {w["port"] for w in reg["workers"].values()}
    for p in range(port_from, port_from + PORT_PROBE_COUNT):
        if p in used:
            continue
        if not port_in_use(p):
            return p
    raise RuntimeError(
        f"no free port in [{port_from}, {port_from + PORT_PROBE_COUNT}); "
        f"check `python fleet.py list` for running workers"
    )


# ----------------------------------------------------------------------------
# opencode binary resolution
# ----------------------------------------------------------------------------

def find_opencode_exe() -> str:
    """Locate the opencode.exe behind any npm shim. Returns absolute path."""
    # 1) Try npm root -g + glob for opencode-*/bin/opencode.exe
    try:
        out = subprocess.run(
            ["npm", "root", "-g"],
            capture_output=True, text=True, timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
        if out.returncode == 0:
            root = pathlib.Path(out.stdout.strip())
            for pkg in root.glob("opencode*"):
                exe = pkg / "bin" / ("opencode.exe" if IS_WINDOWS else "opencode")
                if exe.is_file():
                    return str(exe)
    except (OSError, subprocess.TimeoutExpired, FileNotFoundError):
        pass

    # 2) Fallback: parse the npm shim that `shutil.which` finds
    shim = shutil.which("opencode")
    if not shim:
        raise RuntimeError(
            "opencode not found in PATH; install via `npm install -g opencode-ai`"
        )
    shim_path = pathlib.Path(shim)
    shim_dir = shim_path.parent
    try:
        content = shim_path.read_text(encoding="utf-8", errors="ignore")
    except OSError as e:
        raise RuntimeError(f"failed to read shim at {shim}: {e}")
    m = re.search(
        r'node_modules[/\\]([^/\\\s"\']+[/\\]bin[/\\]opencode(?:\.exe)?)',
        content,
    )
    if m:
        exe = shim_dir / "node_modules" / m.group(1)
        if exe.is_file():
            return str(exe)
        # Try Windows path variant
        exe_alt = shim_dir / m.group(1)
        if exe_alt.is_file():
            return str(exe_alt)

    # 3) Hardcoded fallback for standard npm global install locations
    for candidate in [
        shim_dir / "node_modules" / "opencode-ai" / "bin" / ("opencode.exe" if IS_WINDOWS else "opencode"),
        pathlib.Path(os.path.expanduser("~"))
        / "AppData" / "Roaming" / "npm"
        / "node_modules" / "opencode-ai" / "bin" / ("opencode.exe" if IS_WINDOWS else "opencode"),
    ]:
        if candidate.is_file():
            return str(candidate)

    raise RuntimeError(
        "could not find opencode.exe; install via `npm install -g opencode-ai`"
    )


# ----------------------------------------------------------------------------
# auth + health
# ----------------------------------------------------------------------------

def get_password() -> str:
    pwd = os.environ.get(PASSWORD_ENV)
    if not pwd:
        raise RuntimeError(
            f"{PASSWORD_ENV} env var is not set. Set it before starting workers, e.g.:\n"
            f"  PowerShell:  $env:{PASSWORD_ENV} = 'some-strong-value'\n"
            f"  bash:        export {PASSWORD_ENV}='some-strong-value'"
        )
    return pwd


def _auth() -> tuple[str, str]:
    return (SERVER_USERNAME, get_password())


def health(port: int) -> dict:
    try:
        r = httpx.get(
            f"http://127.0.0.1:{port}/global/health",
            auth=_auth(),
            timeout=HEALTH_CHECK_TIMEOUT_S,
        )
        if r.status_code == 200:
            return r.json()
    except (httpx.HTTPError, ValueError):
        pass
    return {"healthy": False}


def wait_ready(port: int, timeout: float) -> Optional[dict]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        h = health(port)
        if h.get("healthy"):
            return h
        time.sleep(HEALTH_POLL_S)
    return None


# ----------------------------------------------------------------------------
# process helpers
# ----------------------------------------------------------------------------

def _pid_alive(pid: int) -> bool:
    if IS_WINDOWS:
        try:
            out = subprocess.run(
                ["tasklist", "/NH", "/FI", f"PID eq {pid}"],
                capture_output=True, text=True, timeout=3,
                creationflags=CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return bool(re.search(rf"\b{pid}\b", out.stdout))
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _rotate_log_if_needed(log_path: pathlib.Path, max_bytes=5*1024*1024, backup_count=3) -> None:
    if log_path.exists() and log_path.stat().st_size > max_bytes:
        for i in range(backup_count - 1, 0, -1):
            older = log_path.with_suffix(f".log.{i}")
            newer = log_path.with_suffix(f".log.{i - 1}")
            if older.exists():
                older.unlink()
            if newer.exists():
                newer.rename(older)
        log_path.rename(log_path.with_suffix(".log.0"))


def _kill_pid(pid: int) -> None:
    if IS_WINDOWS:
        subprocess.run(
            ["taskkill", "/F", "/PID", str(pid)],
            check=False, capture_output=True,
            creationflags=CREATE_NO_WINDOW,
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


# ----------------------------------------------------------------------------
# start
# ----------------------------------------------------------------------------

def cmd_start(args: argparse.Namespace) -> int:
    reg = load_registry()
    password = get_password()
    exe = find_opencode_exe()
    LOGS.mkdir(parents=True, exist_ok=True)

    if args.name:
        names = [args.name]
    else:
        existing = set(reg["workers"].keys())
        names = [n for n in NAMES if n not in existing][: args.count]
        if len(names) < args.count:
            print(
                f"warn: only {len(names)} name(s) available, requested {args.count} "
                f"(max {len(NAMES)}; clean up first to free names)",
                file=sys.stderr,
            )

    if not names:
        print("error: no workers to start", file=sys.stderr)
        return 2

    cwd = pathlib.Path(args.cwd).resolve()
    if not cwd.is_dir():
        print(f"error: --cwd {args.cwd} is not a directory", file=sys.stderr)
        return 2

    started: list[tuple[str, int, int]] = []  # (name, port, pid)
    for name in names:
        if name in reg["workers"]:
            print(f"skip {name}: already in registry (stop it first or pick another name)")
            continue
        try:
            port = next_free_port(reg, args.port_from)
        except RuntimeError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        log_path = LOGS / f"{name}.log"
        _rotate_log_if_needed(log_path)
        log_fh = log_path.open("ab", buffering=0)
        cmd = [
            exe, "serve",
            "--port", str(port),
            "--hostname", "127.0.0.1",
        ]
        env = os.environ.copy()
        env[SERVER_PASSWORD_ENV] = password
        env.setdefault("NO_COLOR", "1")
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(cwd),
                env=env,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
                close_fds=True,
            )
        except OSError as e:
            print(f"error: failed to spawn {name}: {e}", file=sys.stderr)
            log_fh.close()
            return 1
        print(f"starting {name} on :{port} (pid {proc.pid}) ...", end="", flush=True)
        ready = wait_ready(port, HEALTH_TIMEOUT_S)
        if not ready:
            print(" FAILED (health timeout)")
            try:
                proc.terminate()
            except OSError:
                pass
            time.sleep(0.5)
            if proc.poll() is None:
                _kill_pid(proc.pid)
            print(f"  see log: {log_path}")
            return 1
        version = ready.get("version", "?")
        print(f" ok (version {version})")
        reg["workers"][name] = {
            "name": name,
            "pid": proc.pid,
            "port": port,
            "cwd": str(cwd),
            "password_env": PASSWORD_ENV,
            "model": args.model,
            "creator": args.creator,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "log_file": str(log_path.relative_to(BASE)),
            "version": version,
        }
        save_registry(reg)
        started.append((name, port, proc.pid))

    if started:
        print()
        print(f"started {len(started)} worker(s):")
        for name, port, pid in started:
            print(f"  - {name:<8} :{port:<5}  pid {pid}  log logs\\{name}.log")
        print()
        print("next steps:")
        print("  python fleet.py list                 # see all workers")
        print("  python fleet.py status <name>        # detailed info")
        print("  python fleet.py stop <name>          # shut it down")
        print("  open http://127.0.0.1:<port>/doc     # browse the OpenAPI")
    return 0


# ----------------------------------------------------------------------------
# stop
# ----------------------------------------------------------------------------

def cmd_stop(args: argparse.Namespace) -> int:
    reg = load_registry()
    if args.all:
        targets = list(reg["workers"].keys())
    elif args.name:
        targets = [args.name]
    else:
        print("error: specify a worker name or --all", file=sys.stderr)
        return 2
    if not targets:
        print("no workers to stop")
        return 0
    dashboard_url = os.environ.get(DASHBOARD_URL_ENV)
    rc = 0
    for name in targets:
        w = reg["workers"].get(name)
        if not w:
            print(f"  {name}: not in registry (skip)")
            continue
        if dashboard_url:
            try:
                httpx.post(
                    f"{dashboard_url}/api/terminals/{name}/unregister",
                    timeout=5.0,
                )
            except Exception:
                pass
        print(f"stopping {name} (pid {w['pid']}, port {w['port']}) ...", end="", flush=True)
        if _pid_alive(w["pid"]):
            try:
                httpx.post(
                    f"http://127.0.0.1:{w['port']}/instance/dispose",
                    auth=_auth(),
                    timeout=2.0,
                )
            except (httpx.HTTPError, RuntimeError):
                pass
            deadline = time.time() + GRACEFUL_STOP_TIMEOUT_S
            while time.time() < deadline and _pid_alive(w["pid"]):
                time.sleep(0.2)
            if _pid_alive(w["pid"]):
                _kill_pid(w["pid"])
                time.sleep(0.3)
        if _pid_alive(w["pid"]):
            print(f" FAILED (pid {w['pid']} still alive)")
            rc = 1
        else:
            print(" ok")
            del reg["workers"][name]
            save_registry(reg)
    return rc


# ----------------------------------------------------------------------------
# list / status
# ----------------------------------------------------------------------------

def _fmt_uptime(started: str) -> str:
    try:
        t = datetime.fromisoformat(started.replace("Z", "+00:00"))
        delta = datetime.now(timezone.utc) - t
        s = int(delta.total_seconds())
        if s < 0:
            return "?"
        if s < 60:
            return f"{s}s"
        if s < 3600:
            return f"{s // 60}m{s % 60}s"
        h, rem = divmod(s, 3600)
        return f"{h}h{rem // 60}m"
    except Exception:
        return "?"


def cmd_list(args: argparse.Namespace) -> int:
    reg = load_registry()
    if not reg["workers"]:
        print("(no workers — run `python fleet.py start --count N` to create some)")
        return 0
    has_pwd = bool(os.environ.get(PASSWORD_ENV))
    print(f"{'NAME':<10} {'PORT':<6} {'PID':<7} {'STATUS':<11} {'UPTIME':<8} {'CWD'}")
    print("-" * 90)
    for name, w in reg["workers"].items():
        alive = _pid_alive(w["pid"])
        if not alive:
            status = "dead"
        elif not has_pwd:
            status = "alive?"
        else:
            h = health(w["port"])
            status = "healthy" if h.get("healthy") else "unhealthy"
        print(
            f"{name:<10} {w['port']:<6} {w['pid']:<7} {status:<11} "
            f"{_fmt_uptime(w['started_at']):<8} {w['cwd']}"
        )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    reg = load_registry()
    if args.name not in reg["workers"]:
        print(f"error: worker {args.name!r} not in registry", file=sys.stderr)
        return 2
    w = reg["workers"][args.name]
    alive = _pid_alive(w["pid"])
    h = health(w["port"]) if alive else {"healthy": False}
    print(f"name:      {w['name']}")
    print(f"port:      {w['port']}")
    print(f"pid:       {w['pid']} ({'alive' if alive else 'dead'})")
    print(f"health:    {'healthy' if h.get('healthy') else 'unhealthy'}")
    if h.get("version"):
        print(f"version:   {h['version']}")
    print(f"cwd:       {w['cwd']}")
    print(f"log:       {w.get('log_file')}")
    print(f"started:   {w['started_at']}  (uptime {_fmt_uptime(w['started_at'])})")
    print(f"model:     {w.get('model') or '(default)'}")
    return 0


# ----------------------------------------------------------------------------
# restart
# ----------------------------------------------------------------------------

def cmd_restart(args: argparse.Namespace) -> int:
    reg = load_registry()
    if args.name not in reg["workers"]:
        print(f"error: worker {args.name!r} not in registry", file=sys.stderr)
        return 2
    w = reg["workers"][args.name]

    # Stop the worker (direct PID kill + registry cleanup)
    print(f"restarting {args.name} (pid {w['pid']}, port {w['port']}) ...", end="", flush=True)
    if _pid_alive(w["pid"]):
        try:
            httpx.post(
                f"http://127.0.0.1:{w['port']}/instance/dispose",
                auth=_auth(), timeout=2.0,
            )
        except (httpx.HTTPError, RuntimeError):
            pass
        deadline = time.time() + GRACEFUL_STOP_TIMEOUT_S
        while time.time() < deadline and _pid_alive(w["pid"]):
            time.sleep(0.2)
        if _pid_alive(w["pid"]):
            _kill_pid(w["pid"])
            time.sleep(0.3)

    # Remove from registry
    del reg["workers"][args.name]
    save_registry(reg)

    # Start with same config
    return cmd_start(argparse.Namespace(
        name=args.name,
        count=1,
        port_from=w["port"],
        cwd=w["cwd"],
        model=w.get("model"),
    ))


# ----------------------------------------------------------------------------
# logs
# ----------------------------------------------------------------------------

def cmd_logs(args: argparse.Namespace) -> int:
    reg = load_registry()
    w = reg["workers"].get(args.name)
    if not w:
        print(f"error: worker {args.name!r} not in registry", file=sys.stderr)
        return 2
    log = BASE / w["log_file"]
    if not log.exists():
        print(f"(no log file at {log})")
        return 0
    if args.follow:
        try:
            with log.open("rb") as f:
                f.seek(0, 2)
                while True:
                    line = f.readline()
                    if not line:
                        time.sleep(0.5)
                        if not _pid_alive(w["pid"]):
                            break
                        continue
                    sys.stdout.buffer.write(line)
                    sys.stdout.buffer.flush()
        except KeyboardInterrupt:
            return 0
    else:
        with log.open("rb") as f:
            data = f.read()
        lines = data.splitlines()[-args.tail:]
        if lines:
            sys.stdout.buffer.write(b"\n".join(lines) + b"\n")
    return 0


# ----------------------------------------------------------------------------
# clean
# ----------------------------------------------------------------------------

def cmd_clean(args: argparse.Namespace) -> int:
    reg = load_registry()
    if reg["workers"]:
        rc = cmd_stop(argparse.Namespace(name=None, all=True))
        if rc != 0:
            print("warn: some workers failed to stop", file=sys.stderr)

    dashboard_url = os.environ.get(DASHBOARD_URL_ENV)
    if dashboard_url:
        try:
            r = httpx.get(f"{dashboard_url}/api/terminals", timeout=5.0)
            if r.status_code == 200:
                data = r.json()
                for name in data.get("terminals", {}):
                    try:
                        httpx.post(
                            f"{dashboard_url}/api/terminals/{name}/unregister",
                            timeout=5.0,
                        )
                    except Exception:
                        pass
        except Exception:
            pass

    if REGISTRY.exists():
        REGISTRY.unlink()
    print("cleaned: registry removed, all workers stopped")
    return 0


# ----------------------------------------------------------------------------
# prune
# ----------------------------------------------------------------------------

def cmd_prune(args: argparse.Namespace) -> int:
    reg = load_registry()
    removed = []
    for name in list(reg["workers"].keys()):
        w = reg["workers"][name]
        alive = _pid_alive(w["pid"])
        if not alive:
            del reg["workers"][name]
            removed.append(name)
    save_registry(reg)
    if removed:
        print(f"pruned {len(removed)} dead worker(s): {', '.join(removed)}")
    else:
        print("no dead workers to prune")
    return 0


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------

def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="fleet",
        description="opencode fleet manager — manage multiple `opencode serve` workers",
    )
    p.add_argument("--version", action="version", version=f"fleet v{VERSION}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("start", help="start one or more workers")
    s.add_argument("--name", help="explicit name (single worker mode)")
    s.add_argument("--count", type=int, default=1, help="how many workers (default: 1)")
    s.add_argument(
        "--port-from", type=int, default=DEFAULT_PORT_FROM,
        help=f"starting port (default: {DEFAULT_PORT_FROM})",
    )
    s.add_argument(
        "--cwd", default=str(DEFAULT_CWD),
        help=f"working directory (default: {DEFAULT_CWD})",
    )
    s.add_argument("--model", help="default model for the worker (e.g. opencode/gpt-5-nano)")
    s.add_argument("--creator", help="creator label for the worker")
    s.set_defaults(func=cmd_start)

    s = sub.add_parser("stop", help="stop one or more workers")
    s.add_argument("name", nargs="?", help="worker name to stop")
    s.add_argument("--all", action="store_true", help="stop all workers")
    s.set_defaults(func=cmd_stop)

    s = sub.add_parser("list", help="list workers")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("status", help="detailed status of one worker")
    s.add_argument("name", help="worker name")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("restart", help="restart a worker")
    s.add_argument("name", help="worker name")
    s.set_defaults(func=cmd_restart)

    s = sub.add_parser("logs", help="show worker logs")
    s.add_argument("name", help="worker name")
    s.add_argument("--tail", type=int, default=50, help="lines to show (default: 50)")
    s.add_argument("--follow", "-f", action="store_true", help="follow log output")
    s.set_defaults(func=cmd_logs)

    s = sub.add_parser("clean", help="stop all workers and remove registry")
    s.set_defaults(func=cmd_clean)

    s = sub.add_parser("prune", help="remove dead workers from registry")
    s.set_defaults(func=cmd_prune)

    args = p.parse_args(argv)
    try:
        rc = args.func(args)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        rc = 1
    sys.exit(rc)


if __name__ == "__main__":
    sys.exit(main())
