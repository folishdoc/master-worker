#!/usr/bin/env python3
"""Fleet Dashboard v2 — master console + live tool call tracking."""

from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone

import httpx
from flask import Flask, Response, jsonify, render_template, request

BASE = pathlib.Path(__file__).resolve().parent
REGISTRY = BASE / "registry.json"
LOGS = BASE / "logs"
TEMPLATES = BASE / "templates"
MASTER_STATUS = BASE / "master-status.json"

SERVER_USERNAME = "opencode"
PASSWORD_ENV = "OPENCODE_FLEET_PASSWORD"
HEALTH_TIMEOUT = 3.0

DISPATCH_LOG = LOGS / "dispatch.log"
SESSION_LOG = LOGS / "session.log"

app = Flask(__name__, template_folder=str(TEMPLATES))

tool_buffer: dict[str, list[dict]] = defaultdict(list)
TOOL_BUFFER_LOCK = threading.Lock()
TOOL_BUFFER_MAX = 200

master_activity: list[dict] = []
MASTER_ACTIVITY_LOCK = threading.Lock()
MASTER_ACTIVITY_MAX = 200

# Terminal buffer — ALL events (text + tool + system) per entity
terminal_buffer: dict[str, list[dict]] = defaultdict(list)
TERMINAL_BUFFER_LOCK = threading.Lock()
TERMINAL_BUFFER_MAX = 500

def _ts() -> str:
    return datetime.now().isoformat(timespec="seconds")

def _time() -> str:
    return datetime.now().strftime("%H:%M:%S")

# ---------------------------------------------------------------------------
# auth
# ---------------------------------------------------------------------------

def get_password() -> str:
    pwd = os.environ.get(PASSWORD_ENV)
    if not pwd:
        raise RuntimeError(f"{PASSWORD_ENV} env var is not set")
    return pwd

def _auth() -> tuple[str, str]:
    return (SERVER_USERNAME, get_password())

# ---------------------------------------------------------------------------
# registry / health
# ---------------------------------------------------------------------------

def load_registry() -> dict:
    if REGISTRY.exists():
        return json.loads(REGISTRY.read_text(encoding="utf-8"))
    return {"workers": {}}

def check_health(port: int) -> dict | None:
    try:
        r = httpx.get(f"http://127.0.0.1:{port}/global/health", auth=_auth(), timeout=HEALTH_TIMEOUT)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None

def get_sessions(port: int) -> list:
    try:
        r = httpx.get(f"http://127.0.0.1:{port}/session/status", auth=_auth(), timeout=5)
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list):
                return data
            if isinstance(data, dict) and "data" in data:
                d = data["data"]
                return d if isinstance(d, list) else [d]
            return [data]
    except Exception:
        pass
    return []

def worker_info(name: str, info: dict) -> dict:
    port = info["port"]
    pid = info.get("pid")
    started_at = info.get("started_at")
    h = check_health(port)
    alive = h is not None
    uptime = 0
    if alive and started_at:
        try:
            st = datetime.fromisoformat(started_at)
            uptime = int((datetime.now(st.tzinfo or timezone.utc) - st).total_seconds())
        except Exception:
            pass
    sessions = get_sessions(port) if alive else []
    with TOOL_BUFFER_LOCK:
        calls = list(tool_buffer.get(name, []))
    return {
        "name": name, "port": port, "pid": pid, "alive": alive,
        "version": h.get("version", "?") if h else "?",
        "uptime": uptime, "sessions": sessions,
        "tool_calls": calls[-30:],
    }

# ---------------------------------------------------------------------------
# master status
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Master terminal buffer (from dispatch.log)
# ---------------------------------------------------------------------------

DISPATCH_LOG_LINES: list[str] = []
DISPATCH_LOG_LOCK = threading.Lock()
SESSION_LOG_LINES: list[str] = []

def _feed_lines_to_buffer(lines: list[str], source: str):
    """Feed raw lines into terminal_buffer['master'] with auto-kind detection."""
    if not lines:
        return
    with TERMINAL_BUFFER_LOCK:
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            # Parse structured format: [HH:MM:SS] [kind] text
            if stripped.startswith("[") and "][" in stripped:
                parts = stripped.split("]", 2)
                if len(parts) >= 3:
                    kind_tag = parts[1].lstrip("[").strip()
                    kind = kind_tag if kind_tag in ("input","output","tool","system","error") else "system"
                    text = stripped
                    terminal_buffer["master"].append({
                        "kind": kind, "ts": _time(), "source": source,
                        "text": text,
                    })
                    continue
            # Fallback: auto-detect
            kind = "system"
            if "error" in stripped.lower(): kind = "error"
            elif "→" in stripped or "✓" in stripped: kind = "tool"
            elif stripped.startswith("{"): continue  # skip JSON blocks
            terminal_buffer["master"].append({
                "kind": kind, "ts": _time(), "source": source,
                "text": stripped,
            })
        if len(terminal_buffer["master"]) > TERMINAL_BUFFER_MAX:
            del terminal_buffer["master"][:50]

def _read_new_lines(log_path: pathlib.Path, seen_lines: list[str]) -> list[str]:
    """Read new lines from a log file since last read."""
    if not log_path.exists():
        return []
    content = log_path.read_text(encoding="utf-8", errors="replace")
    all_lines = content.splitlines()
    new_lines = all_lines[len(seen_lines):]
    seen_lines[:] = all_lines  # update in-place
    return new_lines

def refresh_master_buffer():
    """Read new lines from dispatch.log and session.log into terminal_buffer['master']."""
    global DISPATCH_LOG_LINES, SESSION_LOG_LINES
    with DISPATCH_LOG_LOCK:
        dl_new = _read_new_lines(DISPATCH_LOG, DISPATCH_LOG_LINES)
    _feed_lines_to_buffer(dl_new, "dispatch")
    sl_new = _read_new_lines(SESSION_LOG, SESSION_LOG_LINES)
    _feed_lines_to_buffer(sl_new, "master")


# ---------------------------------------------------------------------------
# Fleet management helpers (invoke fleet.py subprocess)
# ---------------------------------------------------------------------------

FLEET_PY = BASE / "fleet.py"

def _fleet_run(*args: str, timeout: float = 15) -> tuple[int, str]:
    """Run a fleet.py subcommand and return (returncode, output_text)."""
    env = os.environ.copy()
    if PASSWORD_ENV in env:
        env[PASSWORD_ENV] = env[PASSWORD_ENV]
    try:
        r = subprocess.run(
            [sys.executable, str(FLEET_PY), *args],
            capture_output=True, text=True, timeout=timeout,
            env=env,
        )
        output = (r.stdout + r.stderr).strip()
        return r.returncode, output
    except subprocess.TimeoutExpired:
        return 1, f"超时 ({timeout}s)"
    except Exception as e:
        return 1, str(e)

def read_master_status() -> dict:
    if MASTER_STATUS.exists():
        try:
            data = json.loads(MASTER_STATUS.read_text(encoding="utf-8"))
            data.setdefault("current_task", "")
            data.setdefault("subtasks", [])
            data.setdefault("dispatched", [])
            data.setdefault("session_id", "")
            data.setdefault("history", [])
            return data
        except Exception:
            pass
    return {"current_task": "", "subtasks": [], "dispatched": [], "session_id": "", "history": []}

# ---------------------------------------------------------------------------
# Worker SSE listeners
# ---------------------------------------------------------------------------

WORKER_SSE_THREADS: dict[str, threading.Thread] = {}

def parse_worker_event(data: dict) -> dict | None:
    """Parse a raw SSE event from worker /event endpoint.

    opencode /event SSE format (one event per line):
      data: {"id":"evt_xxx","type":"message.part.updated","properties":{
        "sessionID":"ses_xxx","part":{"id":"...","type":"tool|text",
          "tool":"bash","state":{"status":"running|completed","input":{...},"output":"..."}}
      }}

    Session events:
      session.idle, session.created, session.status, session.error
    """
    if not isinstance(data, dict):
        return None
    ev_type = data.get("type", "")
    props = data.get("properties", {}) or {}
    t = _time()

    # ── session lifecycle events ──
    if ev_type == "session.idle" or (ev_type == "session.status" and (props.get("status") or {}).get("type") == "idle"):
        return {"kind": "system", "ts": t, "source": "", "text": "── 会话结束 ──"}
    if ev_type == "session.error":
        err = props.get("error", "?")
        return {"kind": "error", "ts": t, "source": "", "text": f"会话错误: {err}"}

    # ── message.part.updated ──
    if ev_type != "message.part.updated":
        return None

    part = props.get("part") or {}
    ptype = part.get("type", "")

    # ── text part (AI response) ──
    if ptype == "text":
        text = part.get("text", "") or part.get("delta", "")
        if text:
            return {"kind": "output", "ts": t, "source": "", "text": str(text)[:5000]}

    # ── tool part ──
    if ptype == "tool":
        state = part.get("state") or {}
        status = state.get("status", "")
        tool_name = part.get("tool", "?")
        inp = state.get("input") or {}
        out = state.get("output", "")

        # Format input as printable string
        inp_str = str(inp.get("command", "") or inp.get("filePath", "") or json.dumps(inp, ensure_ascii=False))[:5000]
        out_str = str(out)[:5000]

        label = tool_name
        tl = tool_name.lower()
        if "read" in tl: label = "read"
        elif "edit" in tl or "write" in tl: label = "edit"
        elif "bash" in tl or "shell" in tl or "command" in tl: label = "bash"
        elif "grep" in tl or "search" in tl or "glob" in tl: label = "search"
        elif "todowrite" in tl or "todo" in tl: label = "todowrite"
        elif "question" in tl: label = "question"
        elif "think" in tl: label = "think"
        elif "task" in tl or "explore" in tl: label = "task"

        marker = "✓" if status == "completed" else "→" if status == "running" else "·"
        first_line = inp_str.split("\n")[0][:120]
        text = f"{marker} [{label}] {first_line}"

        return {
            "kind": "tool",
            "ts": t, "source": "",
            "text": text,
            "tool": label,
            "status": status,
            "input": inp_str,
            "output": out_str,
            "id": part.get("id", ""),
        }

    return None

def worker_sse_listener(name: str, port: int):
    """Background thread: connect to worker's /event SSE endpoint.

    Captures ALL events (tool calls, text responses, session lifecycle)
    into terminal_buffer[name]. Also stores tool calls in tool_buffer[name]
    for the legacy dashboard timeline.
    """
    url = f"http://127.0.0.1:{port}/event"
    auth = _auth()
    skip_connect_log = False
    while True:
        try:
            with httpx.Client(auth=auth, timeout=None) as client:
                with client.stream("GET", url) as resp:
                    if not skip_connect_log:
                        _push_terminal("master", "system", f"[{name}] SSE 已连接")
                        skip_connect_log = True
                    buf = ""
                    for chunk in resp.iter_text():
                        buf += chunk
                        while "\n" in buf:
                            line, buf = buf.split("\n", 1)
                            line = line.strip()
                            if line.startswith("data: "):
                                try:
                                    raw = json.loads(line[6:])
                                    ev_type = raw.get("type", "")
                                    props = raw.get("properties", {}) or {}

                                    # → tool_buffer (tool calls for legacy timeline)
                                    if ev_type == "message.part.updated":
                                        part = props.get("part") or {}
                                        if part.get("type") == "tool":
                                            state = part.get("state") or {}
                                            inp = state.get("input") or {}
                                            tool_entry = {
                                                "id": part.get("id", ""),
                                                "status": state.get("status", ""),
                                                "tool": part.get("tool", "?"),
                                                "tool_type": "tool",
                                                "input": str(inp.get("command", "") or inp.get("filePath", "") or json.dumps(inp, ensure_ascii=False))[:5000],
                                                "output": str(state.get("output", ""))[:5000],
                                                "ts": _ts(),
                                            }
                                            with TOOL_BUFFER_LOCK:
                                                b = tool_buffer[name]
                                                b.append(tool_entry)
                                                if len(b) > TOOL_BUFFER_MAX:
                                                    del b[:50]

                                    # → terminal_buffer (all events)
                                    te = parse_worker_event(raw)
                                    if te:
                                        te["source"] = name
                                        with TERMINAL_BUFFER_LOCK:
                                            buf_list = terminal_buffer[name]
                                            buf_list.append(te)
                                            if len(buf_list) > TERMINAL_BUFFER_MAX:
                                                del buf_list[:50]
                                except json.JSONDecodeError:
                                    pass
        except httpx.ConnectError:
            _push_terminal("master", "system", f"[{name}] 连接断开，等待重连...")
            skip_connect_log = False
        except Exception:
            pass
        time.sleep(5)


def _push_terminal(entity: str, kind: str, text: str):
    """Quick helper to push a line into a terminal buffer."""
    entry = {"kind": kind, "ts": _time(), "source": entity if entity != "master" else "", "text": text}
    with TERMINAL_BUFFER_LOCK:
        buf = terminal_buffer[entity]
        buf.append(entry)
        if len(buf) > TERMINAL_BUFFER_MAX:
            del buf[:50]

def start_worker_sse_listeners():
    reg = load_registry()
    for name, info in reg.get("workers", {}).items():
        port = info.get("port")
        if port and name not in WORKER_SSE_THREADS:
            t = threading.Thread(target=worker_sse_listener, args=(name, port), daemon=True)
            t.start()
            WORKER_SSE_THREADS[name] = t

def refresh_worker_listeners():
    reg = load_registry()
    active = set(reg.get("workers", {}).keys())
    for name, info in reg.get("workers", {}).items():
        port = info.get("port")
        if port and name not in WORKER_SSE_THREADS:
            t = threading.Thread(target=worker_sse_listener, args=(name, port), daemon=True)
            t.start()
            WORKER_SSE_THREADS[name] = t
    for name in list(WORKER_SSE_THREADS.keys()):
        if name not in active:
            del WORKER_SSE_THREADS[name]

start_worker_sse_listeners()
refresh_master_buffer()

# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    refresh_worker_listeners()
    return render_template("fleet.html")

@app.route("/terminal/<name>")
def terminal_view(name: str):
    refresh_worker_listeners()
    return render_template("terminal.html", name=name)

@app.route("/api/workers")
def api_workers():
    refresh_worker_listeners()
    reg = load_registry()
    workers = [worker_info(n, i) for n, i in reg.get("workers", {}).items()]
    workers.sort(key=lambda w: w["port"])
    return jsonify(workers)

@app.route("/api/master")
def api_master():
    return jsonify(read_master_status())

@app.route("/api/master", methods=["POST"])
def api_master_update():
    data = request.get_json(silent=True) or {}
    current = read_master_status()
    current.update(data)
    current["updated_at"] = datetime.now().isoformat(timespec="seconds")
    if "append_history" in data:
        current.setdefault("history", []).append(data["append_history"])
    MASTER_STATUS.write_text(
        json.dumps(current, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return jsonify({"status": "ok"})

@app.route("/api/master/activity", methods=["POST"])
def api_master_activity():
    data = request.get_json(silent=True) or {}
    if not data or not isinstance(data, dict):
        return jsonify({"error": "invalid"}), 400
    record = {
        "source": "master",
        "tool": data.get("tool", "?"),
        "status": data.get("status", "completed"),
        "input": str(data.get("input", ""))[:5000],
        "output": str(data.get("output", ""))[:5000],
        "ts": datetime.now().isoformat(timespec="seconds"),
    }
    with MASTER_ACTIVITY_LOCK:
        master_activity.append(record)
        if len(master_activity) > MASTER_ACTIVITY_MAX:
            del master_activity[:50]
    return jsonify({"status": "ok"})

@app.route("/api/workers/<name>/stop", methods=["POST"])
def api_stop_worker(name: str):
    reg = load_registry()
    workers = reg.get("workers", {})
    info = workers.get(name)
    if not info:
        return jsonify({"error": "not found"}), 404
    pid = info.get("pid")
    if pid:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], check=False)
            else:
                os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
    workers.pop(name, None)
    REGISTRY.write_text(
        json.dumps(reg, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return jsonify({"status": "stopped"})

@app.route("/api/workers/<name>/logs")
def api_worker_logs(name: str):
    log_file = LOGS / f"{name}.log"
    if not log_file.exists():
        return jsonify({"name": name, "lines": []})
    count = request.args.get("lines", 50, type=int)
    content = log_file.read_text(encoding="utf-8", errors="replace")
    lines = content.splitlines()
    return jsonify({"name": name, "lines": lines[-count:]})

@app.route("/api/dispatch/log")
def api_dispatch_log():
    if not DISPATCH_LOG.exists():
        return jsonify({"lines": [], "total": 0})
    count = request.args.get("lines", 50, type=int)
    content = DISPATCH_LOG.read_text(encoding="utf-8", errors="replace")
    all_lines = content.splitlines()
    return jsonify({"lines": all_lines[-count:], "total": len(all_lines)})

# ---------------------------------------------------------------------------
# Fleet overview API
# ---------------------------------------------------------------------------

@app.route("/api/fleet")
def api_fleet():
    refresh_worker_listeners()
    reg = load_registry()
    workers = [worker_info(n, i) for n, i in reg.get("workers", {}).items()]
    workers.sort(key=lambda w: w["port"])
    refresh_master_buffer()
    with TERMINAL_BUFFER_LOCK:
        master_preview = [e["text"] for e in terminal_buffer.get("master", [])[-5:]]
    return jsonify({
        "master": read_master_status(),
        "master_preview": master_preview,
        "workers": workers,
    })

# ---------------------------------------------------------------------------
# Terminal stream SSE — per-entity real-time output
# ---------------------------------------------------------------------------

@app.route("/api/terminal/<name>/stream")
def api_terminal_stream(name: str):
    since = request.args.get("since", 0, type=int)
    def generate():
        nonlocal since
        while True:
            if name == "master":
                refresh_master_buffer()
            with TERMINAL_BUFFER_LOCK:
                buf = list(terminal_buffer.get(name, []))
            total = len(buf)
            new_entries = buf[since:]
            if new_entries:
                since = total
                yield f"data: {json.dumps({'lines': new_entries, 'total': total}, ensure_ascii=False)}\n\n"
            time.sleep(1)
    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )

@app.route("/api/terminal/<name>/history")
def api_terminal_history(name: str):
    limit = request.args.get("limit", 100, type=int)
    if name == "master":
        refresh_master_buffer()
    with TERMINAL_BUFFER_LOCK:
        buf = list(terminal_buffer.get(name, []))
    return jsonify({"lines": buf[-limit:], "total": len(buf)})

# ---------------------------------------------------------------------------
# Terminal send — user types something in the terminal view
# ---------------------------------------------------------------------------

@app.route("/api/terminal/<name>/send", methods=["POST"])
def api_terminal_send(name: str):
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    if not text:
        return jsonify({"error": "empty"}), 400

    if name == "master":
        return _handle_master_input(text)
    else:
        return _handle_worker_input(name, text)


def _handle_master_input(text: str):
    """Parse and execute commands typed in the master terminal."""
    parts = text.strip().split(maxsplit=1)
    cmd = parts[0].lower()
    rest = parts[1] if len(parts) > 1 else ""

    _push_terminal("master", "input", f"$ {text}")

    if cmd == "dispatch":
        # dispatch <worker> <prompt...>
        sub_parts = rest.split(maxsplit=1)
        if len(sub_parts) < 2:
            _push_terminal("master", "error", "用法: dispatch <worker> <prompt>")
            return jsonify({"status": "error", "msg": "need worker + prompt"}), 400
        target = sub_parts[0]
        prompt = sub_parts[1]
        _push_terminal("master", "system", f"派发任务到 {target}: {prompt[:60]}...")
        # Run dispatch.py as subprocess — logs go to dispatch.log automatically
        env = os.environ.copy()
        dispatch_py = BASE / "dispatch.py"
        try:
            proc = subprocess.Popen(
                [sys.executable, str(dispatch_py), "run", target, prompt,
                 "--log-file", str(DISPATCH_LOG)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env=env, creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0,
            )
            _push_terminal("master", "system", f"已派发 (PID {proc.pid})，日志实时输出中...")
        except Exception as e:
            _push_terminal("master", "error", f"派发失败: {e}")
        return jsonify({"status": "ok"})

    elif cmd in ("start",):
        if not rest:
            _push_terminal("master", "error", "用法: start <name>")
            return jsonify({"status": "error", "msg": "need name"}), 400
        _push_terminal("master", "system", f"启动 worker {rest}...")
        rc, out = _fleet_run("start", "--name", rest)
        for line in out.splitlines():
            _push_terminal("master", "system" if rc == 0 else "error", f"  {line}")
        return jsonify({"status": "ok" if rc == 0 else "error", "output": out})

    elif cmd in ("stop",):
        target = rest
        if not target:
            _push_terminal("master", "error", "用法: stop <name>")
            return jsonify({"status": "error", "msg": "need name"}), 400
        _push_terminal("master", "system", f"停止 worker {target}...")
        rc, out = _fleet_run("stop", target)
        for line in out.splitlines():
            _push_terminal("master", "system" if rc == 0 else "error", f"  {line}")
        return jsonify({"status": "ok" if rc == 0 else "error", "output": out})

    elif cmd in ("restart",):
        target = rest
        if not target:
            _push_terminal("master", "error", "用法: restart <name>")
            return jsonify({"status": "error", "msg": "need name"}), 400
        _push_terminal("master", "system", f"重启 worker {target}...")
        rc, out = _fleet_run("restart", target)
        for line in out.splitlines():
            _push_terminal("master", "system" if rc == 0 else "error", f"  {line}")
        return jsonify({"status": "ok" if rc == 0 else "error", "output": out})

    elif cmd in ("list", "status", "ls"):
        _push_terminal("master", "system", "查询 worker 列表...")
        rc, out = _fleet_run("list")
        for line in out.splitlines():
            _push_terminal("master", "system", f"  {line}")
        return jsonify({"status": "ok", "output": out})

    else:
        _push_terminal("master", "error", f"未知命令: {cmd}")
        _push_terminal("master", "system", "可用: dispatch <worker> <prompt> | start/stop/restart <name> | list")
        return jsonify({"status": "error", "msg": f"unknown cmd: {cmd}"}), 400


def _handle_worker_input(name: str, text: str):
    """Send a prompt to a worker AI."""
    reg = load_registry()
    w = reg["workers"].get(name)
    if not w:
        return jsonify({"error": f"worker {name} not found"}), 404
    port = w["port"]
    password = get_password()
    auth_ = (SERVER_USERNAME, password)

    _push_terminal(name, "input", f"$ {text}")

    try:
        # Create session
        r = httpx.post(f"http://127.0.0.1:{port}/session", auth=auth_, json={"title": text[:60]}, timeout=5)
        r.raise_for_status()
        sess = r.json()
        session_id = sess["id"]
        _push_terminal(name, "system", f"会话: {session_id[:20]}...")

        # Send prompt
        body = {"parts": [{"type": "text", "text": text}], "agent": "build"}
        httpx.post(f"http://127.0.0.1:{port}/session/{session_id}/prompt_async",
                   auth=auth_, json=body, timeout=5).raise_for_status()

        # The worker SSE listener will capture output automatically
        _push_terminal(name, "system", "已发送，等待 AI 响应...")
        return jsonify({"status": "ok", "session_id": session_id})
    except httpx.HTTPError as e:
        _push_terminal(name, "error", f"发送失败: {e}")
        return jsonify({"error": str(e)}), 500

# ---------------------------------------------------------------------------
# Worker management endpoints (for overview page buttons)
# ---------------------------------------------------------------------------

@app.route("/api/workers/<name>/start", methods=["POST"])
def api_worker_start(name: str):
    _push_terminal("master", "system", f"启动 worker {name}...")
    rc, out = _fleet_run("start", "--name", name)
    for line in out.splitlines():
        _push_terminal("master", "system", f"  {line}")
    return jsonify({"status": "ok" if rc == 0 else "error", "output": out})

@app.route("/api/workers/<name>/restart", methods=["POST"])
def api_worker_restart(name: str):
    _push_terminal("master", "system", f"重启 worker {name}...")
    rc, out = _fleet_run("restart", name)
    for line in out.splitlines():
        _push_terminal("master", "system" if rc == 0 else "error", f"  {line}")
    return jsonify({"status": "ok" if rc == 0 else "error", "output": out})

@app.route("/api/events")
def sse_events():
    def generate():
        while True:
            refresh_worker_listeners()
            reg = load_registry()
            workers = [worker_info(n, i) for n, i in reg.get("workers", {}).items()]
            workers.sort(key=lambda w: w["port"])
            master = read_master_status()
            activity = []
            for w in workers:
                lf = LOGS / f"{w['name']}.log"
                if lf.exists():
                    lines = lf.read_text(encoding="utf-8", errors="replace").splitlines()
                    if lines:
                        activity.append({"name": w["name"], "tail": lines[-3:]})
            with MASTER_ACTIVITY_LOCK:
                m_acts = list(master_activity)

            # Read dispatch log tail
            dl_lines = []
            if DISPATCH_LOG.exists():
                dl_content = DISPATCH_LOG.read_text(encoding="utf-8", errors="replace")
                dl_lines = dl_content.splitlines()[-30:]

            payload = {
                "workers": workers,
                "master": master,
                "master_activity": m_acts[-30:],
                "activity": activity,
                "dispatch_log": dl_lines,
            }
            yield f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
            time.sleep(3)
    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )

if __name__ == "__main__":
    import sys
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5000
    print(f"Fleet Dashboard v3 → http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
