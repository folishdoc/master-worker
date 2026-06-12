#!/usr/bin/env python3
"""opencode 终端监视器 & 多 AI 协作平台。"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone

from flask import Flask, Response, jsonify, render_template, request
import logging
from logging.handlers import RotatingFileHandler

BASE = pathlib.Path(__file__).resolve().parent
LOGS = BASE / "logs"
TEMPLATES = BASE / "templates"
TERMINALS_JSON = BASE / "terminals.json"
GROUPS_JSON = BASE / "groups.json"
TASKS_JSON = BASE / "tasks.json"

LOGS.mkdir(exist_ok=True)

# ── Log rotation for dash.py itself ──
_dash_log = BASE / 'logs' / 'dashboard-server.log'
_handler = RotatingFileHandler(str(_dash_log), maxBytes=5*1024*1024, backupCount=3, encoding='utf-8')
_handler.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
_logger = logging.getLogger('dash')
_logger.addHandler(_handler)
_logger.setLevel(logging.INFO)
# Suppress Flask default log
try:
    import werkzeug
    try:
        werkzeug.serve.WSGIRequestHandler.log = lambda self, type, msg, *args: None
    except AttributeError:
        pass
except ImportError:
    pass

app = Flask(__name__, template_folder=str(TEMPLATES))

# ── Optional bearer token auth ──
DASHBOARD_TOKEN = os.environ.get('DASHBOARD_TOKEN')
if DASHBOARD_TOKEN:
    _logger.info('Dashboard token auth enabled')
else:
    _logger.info('Dashboard token auth disabled (set DASHBOARD_TOKEN to enable)')

def require_auth(f):
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        if DASHBOARD_TOKEN:
            auth = request.headers.get('Authorization', '')
            if not auth.startswith('Bearer ') or auth[7:] != DASHBOARD_TOKEN:
                return jsonify({'error': 'unauthorized'}), 401
        return f(*args, **kwargs)
    return decorated

# ── In-memory terminal output buffers ──
terminal_buffer: dict[str, list[dict]] = defaultdict(list)
TERMINAL_BUFFER_LOCK = threading.Lock()
TERMINAL_BUFFER_MAX = 500

# ── Lock ordering convention (prevent deadlock) ──
# All code paths that acquire both locks MUST acquire them in this order:
LOCK_ORDER = '_data_lock then TERMINAL_BUFFER_LOCK'

# ── Terminal command queues (dashboard → proxy) ──
command_queue: dict[str, list[dict]] = defaultdict(list)
COMMAND_QUEUE_LOCK = threading.Lock()

# ── In-memory data (synced with JSON) ──
_data_lock = threading.Lock()
_terminals: dict = {}
_groups: list = []
_tasks: list = []

# ── Helpers ──

def _time() -> str:
    return datetime.now().strftime("%H:%M:%S")

def _ts() -> str:
    return datetime.now().isoformat(timespec="seconds")

def _uptime(registered_at: str | None) -> int:
    if not registered_at:
        return 0
    try:
        st = datetime.fromisoformat(registered_at)
        return int((datetime.now(st.tzinfo or timezone.utc) - st).total_seconds())
    except Exception:
        return 0

def _fmt_uptime(seconds: int) -> str:
    if seconds <= 0:
        return ""
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds//60}m{seconds%60}s"
    return f"{seconds//3600}h{(seconds%3600)//60}m"

# ── Data persistence ──

def _read_json(path: pathlib.Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default

def _write_json(path: pathlib.Path, data):
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    tmp.replace(path)

def _load_all():
    global _terminals, _groups, _tasks
    with _data_lock:
        _terminals = _read_json(TERMINALS_JSON, {})
        _groups = _read_json(GROUPS_JSON, {"groups": []}).get("groups", [])
        _tasks = _read_json(TASKS_JSON, [])

def _save_terminals():
    _write_json(TERMINALS_JSON, _terminals)

def _save_groups():
    _write_json(GROUPS_JSON, {"groups": _groups})

def _save_tasks():
    _write_json(TASKS_JSON, _tasks)

# ── Terminal buffer ──

def _push_terminal(entity: str, kind: str, text: str):
    entry = {"kind": kind, "ts": _time(), "ts_epoch": time.time(), "source": entity, "text": text}
    with TERMINAL_BUFFER_LOCK:
        buf = terminal_buffer[entity]
        buf.append(entry)
        if len(buf) > TERMINAL_BUFFER_MAX:
            cutoff = int(TERMINAL_BUFFER_MAX * 0.8)
            del buf[:len(buf) - cutoff]

def _classify_line(text: str) -> str:
    stripped = text.strip()
    if not stripped:
        return "system"
    if stripped.startswith("→") or stripped.startswith("✓"):
        return "tool"
    if "error" in stripped.lower():
        return "error"
    return "output"

# ── Task status auto-update ──

def _task_status_checker():
    while True:
        time.sleep(15)
        now = time.time()
        changed = False
        with _data_lock:
            for task in _tasks:
                if task["status"] not in ("pending", "in_progress"):
                    continue
                target = task.get("to", "")
                with TERMINAL_BUFFER_LOCK:
                    buf = list(terminal_buffer.get(target, []))
                cutoff = now - 300
                recent = [e for e in buf if e.get("ts_epoch", 0) >= cutoff]
                has_tool = any(e.get("kind") == "tool" for e in recent)
                if has_tool and task["status"] == "pending":
                    task["status"] = "in_progress"
                    changed = True
                elif task["status"] == "in_progress" and not recent:
                    task["status"] = "completed"
                    task["completed_at"] = _ts()
                    changed = True
            if changed:
                _save_tasks()


def _cascade_unregister(name):
    children = [n for n, info in list(_terminals.items()) if info.get('parent') == name]
    for child in children:
        _cascade_unregister(child)
    terminal_buffer.pop(name, None)
    command_queue.pop(name, None)
    _terminals.pop(name, None)


# ── Heartbeat timeout cleanup ──

def _heartbeat_cleaner():
    while True:
        time.sleep(30)
        now = time.time()
        changed = False
        with _data_lock:
            to_remove = []
            for name, info in _terminals.items():
                hb = info.get("last_heartbeat")
                if hb:
                    try:
                        hb_ts = datetime.fromisoformat(hb).timestamp()
                        if now - hb_ts > 300:
                            to_remove.append(name)
                        elif now - hb_ts > 60:
                            if info.get("alive") is not False:
                                info["alive"] = False
                                changed = True
                    except Exception:
                        pass
            for name in to_remove:
                _push_terminal("system", "system", f"[{name}] 超时移除")
                _cascade_unregister(name)
                changed = True
            if changed:
                _save_terminals()
                _save_groups()

# ──────────────────────────────────────────────
# API: Terminal management
# ──────────────────────────────────────────────

@app.route("/api/terminals/register", methods=["POST"])
@require_auth
def api_terminal_register():
    data = request.get_json(silent=True) or {}
    name = data.get("name")
    if not name:
        return jsonify({"error": "name required"}), 400
    with _data_lock:
        _terminals[name] = {
            "name": name,
            "role": data.get("role", "implementer"),
            "pid": data.get("pid"),
            "cwd": data.get("cwd"),
            "group": data.get("group"),
            "parent": data.get("parent"),
            "alive": True,
            "registered_at": _ts(),
            "last_heartbeat": _ts(),
        }
        _save_terminals()
    _push_terminal(name, "system", f"终端已注册 (role={data.get('role','?')})")
    return jsonify({"status": "ok"})

@app.route("/api/terminals/<name>/output", methods=["POST"])
@require_auth
def api_terminal_output(name: str):
    data = request.get_json(silent=True) or {}
    lines = data.get("lines", [])
    with TERMINAL_BUFFER_LOCK:
        buf = terminal_buffer[name]
        for line in lines:
            text = line.get("text", "")
            kind = line.get("kind") or _classify_line(text)
            buf.append({"kind": kind, "ts": _time(), "ts_epoch": time.time(), "source": name, "text": text})
        if len(buf) > TERMINAL_BUFFER_MAX:
            cutoff = int(TERMINAL_BUFFER_MAX * 0.8)
            del buf[:len(buf) - cutoff]
    return jsonify({"status": "ok"})

@app.route("/api/terminals/<name>/heartbeat", methods=["POST"])
@require_auth
def api_terminal_heartbeat(name: str):
    with _data_lock:
        if name in _terminals:
            _terminals[name]["last_heartbeat"] = _ts()
            if not _terminals[name].get("alive"):
                _terminals[name]["alive"] = True
            _save_terminals()
    return jsonify({"status": "ok"})

@app.route("/api/terminals/<name>/unregister", methods=["POST"])
@require_auth
def api_terminal_unregister(name: str):
    with _data_lock:
        _cascade_unregister(name)
        _save_terminals()
    return jsonify({"status": "ok"})

@app.route("/api/terminals", methods=["GET"])
def api_terminals_list():
    with _data_lock:
        result = dict(_terminals)
    # Enrich with buffer info
    for name, info in result.items():
        with TERMINAL_BUFFER_LOCK:
            buf = list(terminal_buffer.get(name, []))
        info["recent_output"] = [e["text"] for e in buf[-10:]]
        info["output_count"] = len(buf)
    return jsonify({"terminals": result})

@app.route("/api/terminals/<name>/summary", methods=["GET"])
def api_terminal_summary(name: str):
    with _data_lock:
        info = _terminals.get(name)
    if not info:
        return jsonify({"error": "not found"}), 404
    with TERMINAL_BUFFER_LOCK:
        buf = list(terminal_buffer.get(name, []))
    # Find current task
    current_task = "无"
    with _data_lock:
        recent_tasks = [t for t in _tasks if t.get("to") == name]
        if recent_tasks:
            current_task = recent_tasks[-1].get("task", "无")
    return jsonify({
        "name": name,
        "alive": info.get("alive", False),
        "role": info.get("role", "implementer"),
        "current_task": current_task,
        "uptime": _fmt_uptime(_uptime(info.get("registered_at"))),
        "recent_output": [e["text"] for e in buf[-20:]],
        "last_activity": "刚刚" if buf else "无",
    })

# ── Command queue ──

@app.route("/api/terminals/<name>/pending-commands", methods=["GET"])
def api_terminal_pending_commands(name: str):
    with COMMAND_QUEUE_LOCK:
        cmds = list(command_queue.pop(name, []))
    return jsonify({"commands": cmds})

@app.route("/api/terminals/<name>/stdin", methods=["POST"])
@require_auth
def api_terminal_stdin(name: str):
    data = request.get_json(silent=True) or {}
    text = data.get("text", "").strip()
    if not text:
        return jsonify({"error": "empty"}), 400
    from_ = data.get("from", "dashboard")
    with COMMAND_QUEUE_LOCK:
        command_queue[name].append({"type": "stdin", "text": text, "from": from_})
    return jsonify({"status": "ok", "queued": True})

@app.route("/api/terminals/<name>/interrupt", methods=["POST"])
@require_auth
def api_terminal_interrupt(name: str):
    with COMMAND_QUEUE_LOCK:
        command_queue[name].append({"type": "interrupt"})
    return jsonify({"status": "ok"})

# ── Spawn ──

@app.route("/api/terminals/spawn", methods=["POST"])
def api_terminal_spawn():
    """已弃用：在新架构中，worker 通过 fleet.py 或 opencode serve 管理。
    终端通过 manager_sidecar.py 或 fleet.py 注册。"""
    return jsonify({
        "error": "在新架构中已弃用。请使用 fleet.py 管理 worker，或直接启动 opencode --agent manager。",
        "deprecated": True,
    }), 501

# ──────────────────────────────────────────────
# API: Group management
# ──────────────────────────────────────────────

@app.route("/api/groups", methods=["GET"])
def api_groups_list():
    with _data_lock:
        result = list(_groups)
    # Enrich with terminal counts
    for g in result:
        gid = g.get("id", "")
        g["terminal_count"] = sum(
            1 for t in _terminals.values() if t.get("group") == gid
        )
    return jsonify({"groups": result})

@app.route("/api/groups", methods=["POST"])
@require_auth
def api_group_create():
    data = request.get_json(silent=True) or {}
    gid = data.get("id", "").strip()
    if not gid:
        return jsonify({"error": "id required"}), 400
    with _data_lock:
        if any(g.get("id") == gid for g in _groups):
            return jsonify({"error": "id exists"}), 409
        _groups.append({
            "id": gid,
            "name": data.get("name", gid),
            "color": data.get("color", "#667eea"),
            "order": data.get("order", len(_groups)),
            "manager": data.get("manager"),
            "members": data.get("members", []),
            "max_implementers": data.get("max_implementers", 5),
        })
        _save_groups()
    return jsonify({"status": "ok"})

@app.route("/api/groups/<gid>", methods=["PUT"])
@require_auth
def api_group_update(gid: str):
    data = request.get_json(silent=True) or {}
    with _data_lock:
        for g in _groups:
            if g.get("id") == gid:
                for key in ("name", "color", "order", "manager", "max_implementers"):
                    if key in data:
                        g[key] = data[key]
                _save_groups()
                return jsonify({"status": "ok"})
    return jsonify({"error": "not found"}), 404

@app.route("/api/groups/<gid>", methods=["DELETE"])
@require_auth
def api_group_delete(gid: str):
    with _data_lock:
        for g in list(_groups):
            if g.get("id") == gid:
                _groups.remove(g)
                # Un-group terminals in this group
                for t in _terminals.values():
                    if t.get("group") == gid:
                        t["group"] = None
                _save_groups()
                _save_terminals()
                return jsonify({"status": "ok"})
    return jsonify({"error": "not found"}), 404

@app.route("/api/terminals/<name>/group", methods=["POST"])
@require_auth
def api_terminal_set_group(name: str):
    data = request.get_json(silent=True) or {}
    gid = data.get("group_id")
    with _data_lock:
        if name not in _terminals:
            return jsonify({"error": "terminal not found"}), 404
        _terminals[name]["group"] = gid
        _save_terminals()
    return jsonify({"status": "ok"})

# ──────────────────────────────────────────────
# API: Task management
# ──────────────────────────────────────────────

@app.route("/api/tasks", methods=["GET"])
def api_tasks_list():
    group = request.args.get("group")
    with _data_lock:
        result = list(_tasks)
    if group:
        result = [t for t in result if t.get("group") == group]
    result.sort(key=lambda t: t.get("dispatched_at", ""), reverse=True)
    return jsonify({"tasks": result})

@app.route("/api/tasks", methods=["POST"])
@require_auth
def api_task_create():
    data = request.get_json(silent=True) or {}
    task = {
        "id": f"t_{int(time.time())}_{hash(str(data)) % 10000}",
        "group": data.get("group"),
        "from": data.get("from", "manager"),
        "to": data.get("to"),
        "task": data.get("task", ""),
        "status": "pending",
        "dispatched_at": _ts(),
        "completed_at": None,
    }
    if not task["to"] or not task["task"]:
        return jsonify({"error": "to and task required"}), 400
    with _data_lock:
        _tasks.append(task)
        _save_tasks()
    return jsonify({"status": "ok", "task": task})

@app.route("/api/tasks/<tid>", methods=["PUT"])
@require_auth
def api_task_update(tid: str):
    data = request.get_json(silent=True) or {}
    with _data_lock:
        for t in _tasks:
            if t.get("id") == tid:
                if "status" in data:
                    t["status"] = data["status"]
                    if data["status"] in ("completed", "failed"):
                        t["completed_at"] = _ts()
                _save_tasks()
                return jsonify({"status": "ok"})
    return jsonify({"error": "not found"}), 404

@app.route("/api/tasks/<tid>", methods=["DELETE"])
@require_auth
def api_task_delete(tid: str):
    with _data_lock:
        for t in list(_tasks):
            if t.get("id") == tid:
                _tasks.remove(t)
                _save_tasks()
                return jsonify({"status": "ok"})
    return jsonify({"error": "not found"}), 404

# ──────────────────────────────────────────────
# API: SSE streams
# ──────────────────────────────────────────────

@app.route("/api/terminal/<name>/stream")
def api_terminal_stream(name: str):
    since = request.args.get("since", 0, type=int)
    def generate():
        nonlocal since
        while True:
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
    with TERMINAL_BUFFER_LOCK:
        buf = list(terminal_buffer.get(name, []))
    return jsonify({"lines": buf[-limit:], "total": len(buf)})

# ──────────────────────────────────────────────
# API: Overview data for frontend
# ──────────────────────────────────────────────

@app.route("/api/overview")
def api_overview():
    with _data_lock:
        terms = dict(_terminals)
        grps = list(_groups)
        tks = list(_tasks)
    # Enrich terminals with buffer preview
    for name, info in terms.items():
        with TERMINAL_BUFFER_LOCK:
            buf = list(terminal_buffer.get(name, []))
        info["recent_output"] = [e["text"] for e in buf[-5:]]
        info["uptime"] = _fmt_uptime(_uptime(info.get("registered_at")))
    # Enrich groups with terminals
    group_terms: dict[str, list] = defaultdict(list)
    for name, info in terms.items():
        gid = info.get("group") or "__ungrouped"
        group_terms[gid].append(info)
    return jsonify({
        "terminals": terms,
        "groups": grps,
        "tasks": tks,
        "group_terminals": dict(group_terms),
        "ungrouped": group_terms.get("__ungrouped", []),
    })

# ──────────────────────────────────────────────
# Pages
# ──────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("fleet.html")

@app.route("/terminal/<name>")
def terminal_view(name: str):
    return render_template("terminal.html", name=name)

# ──────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────

if __name__ == "__main__":
    _load_all()
    threading.Thread(target=_heartbeat_cleaner, daemon=True).start()
    threading.Thread(target=_task_status_checker, daemon=True).start()
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5000
    _logger.info(f'Dashboard starting on http://127.0.0.1:{port}')
    print(f"opencode 终端监视器 → http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
