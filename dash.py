#!/usr/bin/env python3
"""Fleet Dashboard — Web UI for opencode fleet management.

Usage:
    python dash.py [port]

Opens a web dashboard at http://127.0.0.1:<port> (default 5000).
"""

from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
import time
from datetime import datetime, timezone

import httpx
from flask import Flask, Response, jsonify, render_template, request

BASE = pathlib.Path(__file__).resolve().parent
REGISTRY = BASE / "registry.json"
LOGS = BASE / "logs"
TEMPLATES = BASE / "templates"

SERVER_USERNAME = "opencode"
PASSWORD_ENV = "OPENCODE_FLEET_PASSWORD"
HEALTH_TIMEOUT = 3.0

app = Flask(__name__, template_folder=str(TEMPLATES))

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def get_password() -> str:
    pwd = os.environ.get(PASSWORD_ENV)
    if not pwd:
        raise RuntimeError(f"{PASSWORD_ENV} env var is not set")
    return pwd


def _auth() -> tuple[str, str]:
    return (SERVER_USERNAME, get_password())


def load_registry() -> dict:
    if REGISTRY.exists():
        return json.loads(REGISTRY.read_text(encoding="utf-8"))
    return {"workers": {}}


def check_health(port: int) -> dict | None:
    try:
        r = httpx.get(
            f"http://127.0.0.1:{port}/global/health",
            auth=_auth(),
            timeout=HEALTH_TIMEOUT,
        )
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


def get_sessions(port: int) -> list:
    try:
        r = httpx.get(
            f"http://127.0.0.1:{port}/session/status",
            auth=_auth(),
            timeout=5,
        )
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

    return {
        "name": name,
        "port": port,
        "pid": pid,
        "alive": alive,
        "version": h.get("version", "?") if h else "?",
        "uptime": uptime,
        "sessions": sessions,
    }


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return render_template("dashboard.html")


@app.route("/api/workers")
def api_workers():
    reg = load_registry()
    workers = [worker_info(n, i) for n, i in reg.get("workers", {}).items()]
    workers.sort(key=lambda w: w["port"])
    return jsonify(workers)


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


@app.route("/api/events")
def sse_events():
    def generate():
        while True:
            reg = load_registry()
            workers = [worker_info(n, i) for n, i in reg.get("workers", {}).items()]
            workers.sort(key=lambda w: w["port"])

            activity = []
            for w in workers:
                lf = LOGS / f"{w['name']}.log"
                if lf.exists():
                    lines = lf.read_text(encoding="utf-8", errors="replace").splitlines()
                    if lines:
                        tail = lines[-min(3, len(lines)):]
                        activity.append({"name": w["name"], "tail": tail})

            payload = {"workers": workers, "activity": activity}
            yield f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
            time.sleep(3)

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# cli
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5000
    print(f"Fleet Dashboard → http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
