#!/usr/bin/env python3
"""Fleet Dashboard v2 — master console + live tool call tracking."""

from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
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

app = Flask(__name__, template_folder=str(TEMPLATES))

tool_buffer: dict[str, list[dict]] = defaultdict(list)
TOOL_BUFFER_LOCK = threading.Lock()
TOOL_BUFFER_MAX = 200

master_activity: list[dict] = []
MASTER_ACTIVITY_LOCK = threading.Lock()
MASTER_ACTIVITY_MAX = 200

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

def parse_tool_event(data: dict) -> dict | None:
    if not isinstance(data, dict):
        return None
    ev_type = data.get("type", "")
    if ev_type != "message.part.updated":
        return None
    props = data.get("properties", {}) or {}
    part_id = props.get("part_id") or data.get("id", "")
    status = props.get("status", "")
    tool_type = props.get("type", "")
    tool_name = props.get("name", "")
    inp = props.get("input", "") or props.get("arguments", "")
    out = props.get("output", "")
    the_type = tool_name or tool_type
    the_input = str(inp)[:5000] if inp else ""
    the_output = str(out)[:5000] if out else ""

    # Tool type icon / label
    label = the_type
    if "read" in the_type.lower():
        # Extract filename from input (typically a path)
        label = "read"
    elif "edit" in the_type.lower() or "write" in the_type.lower():
        label = "edit"
    elif "bash" in the_type.lower() or "shell" in the_type.lower() or "command" in the_type.lower():
        label = "bash"
    elif "todowrite" in the_type.lower() or "todo" in the_type.lower():
        label = "todowrite"
    elif "grep" in the_type.lower() or "search" in the_type.lower() or "glob" in the_type.lower():
        label = "search"
    elif "question" in the_type.lower() or "ask" in the_type.lower():
        label = "question"
    elif "think" in the_type.lower():
        label = "think"
    elif "task" in the_type.lower() or "explore" in the_type.lower():
        label = "task"

    return {
        "id": part_id,
        "status": status,
        "tool": label,
        "tool_type": tool_type,
        "input": the_input,
        "output": the_output,
        "ts": datetime.now().isoformat(timespec="seconds"),
    }

def worker_sse_listener(name: str, port: int):
    url = f"http://127.0.0.1:{port}/api/chat/sse"
    auth = _auth()
    while True:
        try:
            with httpx.Client(auth=auth, timeout=None) as client:
                with client.stream("GET", url) as resp:
                    buf = ""
                    for chunk in resp.iter_text():
                        buf += chunk
                        while "\n" in buf:
                            line, buf = buf.split("\n", 1)
                            line = line.strip()
                            if line.startswith("data: "):
                                try:
                                    parsed = parse_tool_event(json.loads(line[6:]))
                                    if parsed:
                                        with TOOL_BUFFER_LOCK:
                                            b = tool_buffer[name]
                                            b.append(parsed)
                                            if len(b) > TOOL_BUFFER_MAX:
                                                del b[:50]
                                except json.JSONDecodeError:
                                    pass
        except Exception:
            pass
        time.sleep(5)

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

# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    refresh_worker_listeners()
    return render_template("dashboard.html")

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
