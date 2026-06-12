#!/usr/bin/env python3
"""opencode fleet task dispatcher — P2.

Subcommands:
  run      dispatch a task to a worker (sync with live SSE tool-call feed, or async --no-wait)
  follow   attach to an existing session and stream its events
  status   show final result of a session (no SSE; pure REST)
  abort    abort a running session
  list     list sessions on a worker

Each `dispatch.py` invocation writes its live progress to stderr with a `[worker]`
prefix, so multiple parallel invocations interleave cleanly in your terminal.

Output convention:
  - live progress  → stderr
  - final summary  → stdout (or to stdout as JSON if --json)
"""
from __future__ import annotations

VERSION = '2.0.0'

import argparse
import json
import os
import pathlib
import re
import signal
import sys
import time
from typing import Any, Callable, Optional

import httpx

# Force UTF-8 on Windows for proper Chinese/etc. rendering in pipes and consoles.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass

BASE = pathlib.Path(__file__).resolve().parent
REGISTRY = BASE / "registry.json"
PASSWORD_ENV = "OPENCODE_FLEET_PASSWORD"
SERVER_USERNAME = "opencode"
DEFAULT_TIMEOUT = 600.0
HEALTH_TIMEOUT = 3.0
HTTP_TIMEOUT = 10.0
DASHBOARD_URL = os.environ.get("OPENCODE_DASHBOARD", "http://127.0.0.1:5000")
PARENT_TERMINAL = os.environ.get("OPENCODE_TERMINAL_NAME")

# mutable state for SIGINT handler
_abort_requested = False
_current_session: Optional[tuple[int, str]] = None  # (port, session_id)


# ----------------------------------------------------------------------------
# registry + auth
# ----------------------------------------------------------------------------

def load_registry() -> dict:
    """Load the worker registry from registry.json."""
    if not REGISTRY.exists():
        raise RuntimeError(
            f"no registry at {REGISTRY}; start workers first with `python fleet.py start`"
        )
    with REGISTRY.open("r", encoding="utf-8") as f:
        reg = json.load(f)
    if "workers" not in reg or not isinstance(reg["workers"], dict):
        raise RuntimeError(f"malformed registry at {REGISTRY}")
    return reg


def get_password() -> str:
    """Get the fleet password from the environment variable."""
    pwd = os.environ.get(PASSWORD_ENV)
    if not pwd:
        raise RuntimeError(
            f"{PASSWORD_ENV} env var is not set. Set it before running tasks, e.g.:\n"
            f"  PowerShell:  $env:{PASSWORD_ENV} = 'some-strong-value'\n"
            f"  bash:        export {PASSWORD_ENV}='some-strong-value'"
        )
    return pwd


def auth() -> tuple[str, str]:
    """Return HTTP basic auth credentials for API calls."""
    return (SERVER_USERNAME, get_password())


def base_url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def resolve_worker(reg: dict, name: str) -> dict:
    """Look up a worker by name in the registry."""
    if name not in reg["workers"]:
        raise RuntimeError(
            f"worker {name!r} not in registry; available: {', '.join(reg['workers'].keys()) or '(none)'}"
        )
    return reg["workers"][name]


# ----------------------------------------------------------------------------
# HTTP primitives
# ----------------------------------------------------------------------------

def health(port: int) -> dict:
    """Check if a worker's health endpoint is responsive."""
    try:
        r = httpx.get(
            f"{base_url(port)}/global/health", auth=auth(), timeout=HEALTH_TIMEOUT
        )
        if r.status_code == 200:
            return r.json()
    except (httpx.HTTPError, ValueError):
        pass
    return {"healthy": False}


def create_session(port: int, title: Optional[str] = None) -> dict:
    """Create a new session on the given worker."""
    body = {"title": title} if title else {}
    r = httpx.post(
        f"{base_url(port)}/session", auth=auth(), json=body, timeout=HTTP_TIMEOUT
    )
    r.raise_for_status()
    return r.json()


def prompt_async(
    port: int,
    session_id: str,
    text: str,
    agent: str = "build",
    model: Optional[str] = None,
) -> None:
    """Send a prompt to an existing session asynchronously."""
    body: dict = {
        "parts": [{"type": "text", "text": text}],
        "agent": agent,
    }
    if model:
        if "/" not in model:
            raise ValueError(f"--model must be in 'provider/model' format, got {model!r}")
        provider_id, model_id = model.split("/", 1)
        body["model"] = {"providerID": provider_id, "modelID": model_id}
    r = httpx.post(
        f"{base_url(port)}/session/{session_id}/prompt_async",
        auth=auth(), json=body, timeout=HTTP_TIMEOUT,
    )
    r.raise_for_status()


def get_session(port: int, session_id: str) -> dict:
    """Get session metadata by ID."""
    r = httpx.get(
        f"{base_url(port)}/session/{session_id}", auth=auth(), timeout=HTTP_TIMEOUT
    )
    r.raise_for_status()
    return r.json()


def get_session_messages(port: int, session_id: str, limit: int = 300) -> list:
    """Get messages for a given session."""
    r = httpx.get(
        f"{base_url(port)}/session/{session_id}/message",
        auth=auth(), params={"limit": limit}, timeout=15,
    )
    r.raise_for_status()
    return r.json()


def get_session_diff(port: int, session_id: str) -> list:
    """Get file diff for a session."""
    try:
        r = httpx.get(
            f"{base_url(port)}/session/{session_id}/diff",
            auth=auth(), timeout=HTTP_TIMEOUT,
        )
        if r.status_code == 200:
            return r.json()
    except httpx.HTTPError:
        pass
    return []


def abort_session(port: int, session_id: str) -> bool:
    """Abort a running session on a worker."""
    try:
        r = httpx.post(
            f"{base_url(port)}/session/{session_id}/abort",
            auth=auth(), timeout=5,
        )
        return r.status_code == 200 and r.json() is not False
    except httpx.HTTPError:
        return False


def list_sessions(port: int) -> list:
    """List all sessions on a worker."""
    r = httpx.get(
        f"{base_url(port)}/session", auth=auth(), timeout=HTTP_TIMEOUT
    )
    r.raise_for_status()
    return r.json()


def get_session_status_all(port: int) -> dict:
    """Returns status for currently-active sessions only.

    opencode's /session/status endpoint omits sessions that are not running,
    so any session NOT in this map is considered 'done' by inference.
    """
    try:
        r = httpx.get(
            f"{base_url(port)}/session/status", auth=auth(), timeout=5
        )
        if r.status_code == 200:
            return r.json()
    except httpx.HTTPError:
        pass
    return {}


# ----------------------------------------------------------------------------
# SSE parser — single-line `data:` only, no `event:` line (discovered empirically)
# ----------------------------------------------------------------------------

def parse_sse_lines(text_iter) -> dict | None:
    """Parse a single SSE line. Returns the JSON payload or None.

    opencode emits one event per line as:
        data: {"id":"...","type":"...","properties":{...}}

    Blank lines and `:` comments are skipped. Other field types (event:, id:, retry:)
    are ignored. Multi-line data is not used by opencode, so we don't accumulate.
    """
    for raw in text_iter:
        if raw is None:
            return None
        line = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
        line = line.rstrip("\r\n")
        if not line or line.startswith(":"):
            return None
        if line.startswith("data:"):
            payload = line[5:].lstrip()
            if not payload:
                return None
            try:
                return json.loads(payload)
            except json.JSONDecodeError:
                return None
        # ignore event:, id:, retry:, other fields
    return None


# ----------------------------------------------------------------------------
# dashboard integration
# ----------------------------------------------------------------------------

def _dashboard_post(path: str, data: dict, timeout: float = 3):
    """POST to dashboard API (best-effort, swallow errors)."""
    try:
        httpx.post(
            f"{DASHBOARD_URL.rstrip('/')}{path}",
            json=data, timeout=timeout,
        )
    except Exception:
        pass


def register_worker_on_dashboard(worker_name: str, worker_pid: int | None = None, parent: str | None = None):
    """Register a worker terminal on the dashboard so it appears in the UI."""
    _dashboard_post("/api/terminals/register", {
        "name": worker_name,
        "role": "implementer",
        "pid": worker_pid or os.getpid(),
        "cwd": os.getcwd(),
        "parent": parent or PARENT_TERMINAL,
    })


def unregister_worker_on_dashboard(worker_name: str):
    """Unregister a worker terminal from the dashboard."""
    _dashboard_post(f"/api/terminals/{worker_name}/unregister", {})


def push_output_to_dashboard(worker_name: str, text: str, kind: str = "output"):
    """Push a line of output to the worker's terminal buffer on the dashboard."""
    _dashboard_post(f"/api/terminals/{worker_name}/output", {
        "lines": [{"text": text, "kind": kind}],
    })


def push_summary_to_dashboard(
    worker_name: str, session_id: str, duration: float,
    tool_calls: list, files_changed: list, error_msg: str | None = None,
):
    """Push a structured summary block to the dashboard."""
    lines = [
        f"─ session {session_id} ({duration:.1f}s, {len(tool_calls)} tool calls) ─",
    ]
    if error_msg:
        for line in str(error_msg).splitlines():
            lines.append(f"  ! {line}")
    if files_changed:
        lines.append(f"  files changed ({len(files_changed)}):")
        for f in files_changed:
            lines.append(f"    {f['file']}  (+{f['additions']} -{f['deletions']})  {f['status']}")
    for line in lines:
        push_output_to_dashboard(worker_name, line, kind="system")


def make_dashboard_reporter(worker_name: str, enabled: bool = True):
    """Return an on_event handler that pushes live tool calls to the dashboard.

    Returns None if dashboard integration is disabled.
    """
    if not enabled:
        return None

    seen_tool_parts: set[str] = set()

    def on_event(event_type: str, props: dict):
        if event_type == "message.part.updated":
            part = props.get("part") or {}
            pid = part.get("id", "?")
            ptype = part.get("type")
            if ptype != "tool":
                return
            if pid in seen_tool_parts:
                return
            state = part.get("state") or {}
            status = state.get("status", "?")
            if status in ("running", "completed"):
                seen_tool_parts.add(pid)
                inp = state.get("input") or {}
                tool = part.get("tool", "?")
                marker = "✓" if status == "completed" else "→"
                text = f"{marker} [{tool}] {_tool_call_str(tool, inp)}"
                push_output_to_dashboard(worker_name, text, kind="tool")
        elif event_type == "session.text":
            text = (props.get("text") or "").strip()
            if text:
                push_output_to_dashboard(worker_name, text, kind="output")

    return on_event


# ----------------------------------------------------------------------------
# formatting helpers
# ----------------------------------------------------------------------------

def _truncate(s: str, n: int) -> str:
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def _tool_call_str(tool: str, state_input: dict) -> str:
    inp = state_input or {}
    if tool == "read":
        return f"read {_truncate(inp.get('filePath', '?'), 90)}"
    if tool == "bash":
        return f"bash  {_truncate(inp.get('command', '?'), 120)}"
    if tool == "edit":
        return f"edit  {_truncate(inp.get('filePath', '?'), 90)}"
    if tool == "write":
        return f"write {_truncate(inp.get('filePath', '?'), 90)}"
    if tool == "glob":
        return f"glob  {_truncate(inp.get('pattern', '?'), 80)} {_truncate(str(inp.get('path', '')), 40)}".rstrip()
    if tool == "grep":
        return f"grep  {_truncate(inp.get('pattern', '?'), 80)}"
    if tool == "list":
        return "list"
    if tool == "webfetch":
        return f"web   {_truncate(inp.get('url', '?'), 90)}"
    if tool == "task":
        return f"task  {_truncate(inp.get('description', '?'), 80)}"
    if tool == "todowrite":
        return f"todo  ({len(inp.get('todos', []))} items)"
    if tool == "websearch":
        return f"websearch  {_truncate(inp.get('query', '?'), 60)}"
    if tool == "skill":
        return f"skill {_truncate(inp.get('name', '?'), 40)}"
    return tool


# ----------------------------------------------------------------------------
# final-result extraction from messages API
# ----------------------------------------------------------------------------

def extract_final_text(messages: list) -> str:
    """Last assistant message: concat all text parts."""
    for msg in reversed(messages):
        info = msg.get("info", {}) if isinstance(msg, dict) else {}
        if info.get("role") != "assistant":
            continue
        parts = msg.get("parts", []) or []
        texts = [
            p.get("text", "")
            for p in parts
            if isinstance(p, dict) and p.get("type") == "text" and p.get("text")
        ]
        if texts:
            return "\n".join(texts).strip()
    return ""


def extract_tool_calls(messages: list) -> list[dict]:
    """Extract all tool calls from session messages, in order."""
    out: list[dict] = []
    for msg in messages:
        for p in msg.get("parts", []) or []:
            if isinstance(p, dict) and p.get("type") == "tool":
                state = p.get("state") or {}
                inp = state.get("input") or {}
                out.append({
                    "tool": p.get("tool", "?"),
                    "status": state.get("status", "?"),
                    "summary": _tool_call_str(p.get("tool", "?"), inp),
                })
    return out


def extract_files_changed(diff: list) -> list[dict]:
    """Extract file changes from a session diff."""
    out: list[dict] = []
    for d in diff or []:
        if not isinstance(d, dict):
            continue
        out.append({
            "file": d.get("file") or d.get("path") or "?",
            "additions": d.get("additions", 0),
            "deletions": d.get("deletions", 0),
            "status": d.get("status", ""),
        })
    return out


# ----------------------------------------------------------------------------
# SSE event consumer
# ----------------------------------------------------------------------------

def consume_sse_until_idle(
    port: int,
    target_session_id: str,
    worker_name: str,
    timeout: float,
    on_event: Optional[Callable[[dict, dict], None]] = None,
) -> tuple[bool, str]:
    """Subscribe to /event, filter for target_session_id, dispatch to on_event.

    Returns (idle_seen, last_event_type). idle_seen=True means session.idle or
    session.status{type:idle} was observed. Stops on either, on timeout, or on
    stream error.
    """
    url = f"{base_url(port)}/event"
    deadline = time.time() + timeout
    idle_seen = False
    last_type = "?"

    try:
        with httpx.stream(
            "GET", url, auth=auth(),
            timeout=httpx.Timeout(timeout, connect=10),
        ) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if time.time() > deadline:
                    print(f"[{worker_name}] timeout ({timeout}s) reached", file=sys.stderr)
                    break
                ev = parse_sse_lines([line])
                if ev is None:
                    continue
                et = ev.get("type", "?")
                props = ev.get("properties") or {}
                ev_sid = props.get("sessionID")

                # Filter: only events for our session (skip server.* and others)
                if ev_sid is not None and ev_sid != target_session_id:
                    continue
                if et.startswith("server."):
                    # server.connected, server.heartbeat — ignore
                    continue

                last_type = et

                if on_event:
                    on_event(et, props)

                if et == "session.idle":
                    idle_seen = True
                    break
                if et == "session.status":
                    st = (props.get("status") or {}).get("type")
                    if st == "idle":
                        idle_seen = True
                        break
                if et == "session.error":
                    err = props.get("error") or props
                    print(f"[{worker_name}] session error: {err}", file=sys.stderr)
                    idle_seen = True
                    break
    except httpx.HTTPError as e:
        print(f"[{worker_name}] SSE stream error: {e}", file=sys.stderr)

    return idle_seen, last_type


# ----------------------------------------------------------------------------
# live printer
# ----------------------------------------------------------------------------

def make_live_printer(worker_name: str) -> Callable[[str, dict], None]:
    """Return a function that prints live tool calls (deduped by part ID).

    opencode emits tool parts through several state transitions:
        pending (input: {}) → running (input: {...full...}) → completed (output: ...)
    We only print on the first 'running' or 'completed' state so the printed
    line contains the full input. 'pending' alone is never useful.
    """
    seen_tool_parts: set[str] = set()
    pending_tools: dict[str, dict] = {}  # pid -> part dict, awaiting richer state

    def on_event(event_type: str, props: dict):
        if event_type == "message.part.updated":
            part = props.get("part") or {}
            pid = part.get("id", "?")
            ptype = part.get("type")
            if ptype != "tool":
                return
            if pid in seen_tool_parts:
                return
            state = part.get("state") or {}
            status = state.get("status", "?")
            inp = state.get("input") or {}

            # Wait for "running" or "completed" so the input is populated.
            # Fall back to printing the pending snapshot if we never see richer state.
            if status in ("running", "completed"):
                if not inp and pid in pending_tools:
                    inp = (pending_tools[pid].get("state") or {}).get("input") or {}
                seen_tool_parts.add(pid)
                tool = part.get("tool", "?")
                marker = "✓" if status == "completed" else "→"
                print(
                    f"[{worker_name}] {marker} [{tool}] {_tool_call_str(tool, inp)}",
                    file=sys.stderr, flush=True,
                )
            elif status == "pending":
                pending_tools[pid] = part
        # ignore: message.updated (verbose), message.part.delta (stream),
        #         session.created/updated/status/diff/idle, server.*, etc.

    return on_event


# ----------------------------------------------------------------------------
# summary printer
# ----------------------------------------------------------------------------

def print_summary(

    worker_name: str,
    session_id: str,
    messages: list,
    diff: list,
    duration: float,
    json_mode: bool = False,
):
    """Print or emit JSON summary of a completed session."""
    final_text = extract_final_text(messages)
    tool_calls = extract_tool_calls(messages)
    files = extract_files_changed(diff)
    error_msg = extract_session_error(messages)

    if json_mode:
        payload = {
            "session": session_id,
            "duration_s": round(duration, 1),
            "text": final_text,
            "tool_calls": tool_calls,
            "files_changed": files,
            "error": error_msg,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    print(f"[{worker_name}] ── summary ({duration:.1f}s, {len(tool_calls)} tool calls) ──", flush=True)
    if error_msg:
        for line in str(error_msg).splitlines():
            print(f"[{worker_name}]   ! {line}")
    if final_text:
        for line in final_text.splitlines() or [""]:
            print(f"[{worker_name}]   {line}")
    else:
        print(f"[{worker_name}]   (no assistant text returned)")
    if files:
        print(f"[{worker_name}] files changed ({len(files)}):", flush=True)
        for f in files:
            print(
                f"[{worker_name}]   {f['file']}  "
                f"(+{f['additions']} -{f['deletions']})  {f['status']}"
            )


def extract_session_error(messages: list) -> Optional[str]:
    """Extract the first error from session messages, if any."""
    for msg in messages:
        info = msg.get("info", {}) or {}
        err = info.get("error")
        if err:
            return err if isinstance(err, str) else json.dumps(err, ensure_ascii=False)
    return None


# ----------------------------------------------------------------------------
# commands
# ----------------------------------------------------------------------------

def _sigint_handler(signum, frame):
    global _abort_requested
    _abort_requested = True
    if _current_session is not None:
        port, sid = _current_session
        print(f"\n[abort] aborting session {sid}...", file=sys.stderr)
        abort_session(port, sid)


def _retry_with_backoff(fn, max_retries=3, base_delay=1.0, label='operation'):
    """Retry a callable with exponential backoff on HTTP/Runtime errors."""
    last_exc = None
    for attempt in range(max_retries):
        try:
            return fn()
        except (httpx.HTTPError, RuntimeError) as e:
            last_exc = e
            if attempt < max_retries - 1:
                delay = base_delay * (2 ** attempt)
                print(f'  retrying {label} in {delay:.1f}s (attempt {attempt+1}/{max_retries})...', file=sys.stderr, flush=True)
                time.sleep(delay)
    raise last_exc


def cmd_run(args) -> int:
    """Dispatch a task to a worker and optionally wait for completion."""
    global _current_session, _abort_requested
    _abort_requested = False

    try:
        reg = load_registry()
        w = resolve_worker(reg, args.worker)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    port = w["port"]
    name = args.worker

    # Register worker on dashboard if enabled
    use_dashboard = args.dashboard
    if use_dashboard:
        register_worker_on_dashboard(name, w.get("pid"), parent=PARENT_TERMINAL)
        push_output_to_dashboard(name, f"任务已派发至 {name}", kind="system")

    try:
        h = _retry_with_backoff(lambda: health(port), label='health-check')
    except (httpx.HTTPError, RuntimeError) as e:
        print(f"error: worker {name} unhealthy: {e}", file=sys.stderr)
        return 1
    if not h.get("healthy"):
        print(f"error: worker {name} unhealthy: {h}", file=sys.stderr)
        return 1

    title = args.prompt[:60] + ("…" if len(args.prompt) > 60 else "")
    try:
        sess = _retry_with_backoff(lambda: create_session(port, title=title), label='create-session')
    except (httpx.HTTPError, RuntimeError) as e:
        print(f"error: failed to create session: {e}", file=sys.stderr)
        return 1
    session_id = sess["id"]
    print(f"[{name}] session: {session_id}", file=sys.stderr, flush=True)
    print(f"[{name}] prompt:  {_truncate(args.prompt, 80)}", file=sys.stderr, flush=True)
    print(f"[{name}] agent:   {args.agent}", file=sys.stderr, flush=True)

    if use_dashboard:
        push_output_to_dashboard(name, f"会话: {session_id}", kind="system")
        push_output_to_dashboard(name, f"任务: {_truncate(args.prompt, 120)}", kind="system")

    try:
        _retry_with_backoff(lambda: prompt_async(port, session_id, args.prompt, agent=args.agent, model=args.model), label='dispatch-prompt')
    except (httpx.HTTPError, ValueError) as e:
        print(f"error: failed to dispatch prompt: {e}", file=sys.stderr)
        return 1

    if args.no_wait:
        if use_dashboard:
            push_output_to_dashboard(name, "已异步派发（无等待模式）", kind="system")
        if args.json:
            print(json.dumps({
                "session": session_id,
                "worker": name,
                "agent": args.agent,
                "no_wait": True,
            }, ensure_ascii=False))
        else:
            print(f"[{name}] dispatched (no-wait)", file=sys.stderr, flush=True)
            print(f"[{name}]   attach with:  dispatch.py follow {name} {session_id}", flush=True)
        return 0

    # Sync: stream SSE until idle
    on_event = make_live_printer(name)
    dashboard_event = make_dashboard_reporter(name, enabled=use_dashboard)
    if dashboard_event:
        original_on_event = on_event
        def combined_on_event(et, props):
            original_on_event(et, props)
            dashboard_event(et, props)
        on_event = combined_on_event
    _current_session = (port, session_id)
    start = time.time()
    rc = 0
    try:
        old_handler = signal.signal(signal.SIGINT, _sigint_handler)
        try:
            idle, last = consume_sse_until_idle(
                port, session_id, name, args.timeout, on_event=on_event
            )
            if _abort_requested:
                if use_dashboard:
                    push_output_to_dashboard(name, "任务已中止", kind="error")
                rc = 130
            elif not idle:
                print(f"[{name}] SSE ended without idle signal (last: {last})", file=sys.stderr)
                rc = 1
        finally:
            signal.signal(signal.SIGINT, old_handler)
            _current_session = None
            if use_dashboard:
                unregister_worker_on_dashboard(name)
    except KeyboardInterrupt:
        abort_session(port, session_id)
        rc = 130

    duration = time.time() - start
    print(f"[{name}] ── session idle ({duration:.1f}s) ──", file=sys.stderr, flush=True)

    # Fetch final structured data
    try:
        messages = get_session_messages(port, session_id, limit=300)
    except httpx.HTTPError as e:
        print(f"[{name}] warn: failed to fetch messages: {e}", file=sys.stderr)
        messages = []
    try:
        diff = get_session_diff(port, session_id)
    except httpx.HTTPError:
        diff = []

    # Push summary to dashboard
    if use_dashboard:
        tool_calls = extract_tool_calls(messages)
        files_changed = extract_files_changed(diff)
        error_msg = extract_session_error(messages)
        push_summary_to_dashboard(name, session_id, duration, tool_calls, files_changed, error_msg)

    print_summary(name, session_id, messages, diff, duration, json_mode=args.json)
    return rc


def cmd_follow(args) -> int:
    """Attach to an existing session and stream its events to completion."""
    try:
        reg = load_registry()
        w = resolve_worker(reg, args.worker)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    port = w["port"]
    name = args.worker

    use_dashboard = args.dashboard
    if use_dashboard:
        register_worker_on_dashboard(name, w.get("pid"), parent=PARENT_TERMINAL)
        push_output_to_dashboard(name, f"重新接入会话 {args.session_id}", kind="system")

    try:
        on_event = make_live_printer(name)
        dashboard_event = make_dashboard_reporter(name, enabled=use_dashboard)
        if dashboard_event:
            original_on_event = on_event
            def combined_on_event(et, props):
                original_on_event(et, props)
                dashboard_event(et, props)
            on_event = combined_on_event

        start = time.time()
        idle, last = consume_sse_until_idle(
            port, args.session_id, name, args.timeout, on_event=on_event
        )
        duration = time.time() - start
        if not idle:
            print(f"[{name}] SSE ended without idle (last: {last})", file=sys.stderr)
            return 1
        print(f"[{name}] ── session idle ({duration:.1f}s) ──", file=sys.stderr, flush=True)

        # Also print final summary
        try:
            messages = get_session_messages(port, args.session_id, limit=300)
        except httpx.HTTPError as e:
            print(f"[{name}] warn: failed to fetch messages: {e}", file=sys.stderr)
            messages = []
        try:
            diff = get_session_diff(port, args.session_id)
        except httpx.HTTPError:
            diff = []

        if use_dashboard:
            tool_calls = extract_tool_calls(messages)
            files_changed = extract_files_changed(diff)
            error_msg = extract_session_error(messages)
            push_summary_to_dashboard(name, args.session_id, duration, tool_calls, files_changed, error_msg)

        print_summary(name, args.session_id, messages, diff, duration, json_mode=args.json)
        return 0
    finally:
        if use_dashboard:
            unregister_worker_on_dashboard(name)


def cmd_status(args) -> int:
    """Show the final result of a completed session."""
    try:
        reg = load_registry()
        w = resolve_worker(reg, args.worker)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    port = w["port"]

    try:
        sess = get_session(port, args.session_id)
        messages = get_session_messages(port, args.session_id, limit=300)
        diff = get_session_diff(port, args.session_id)
    except httpx.HTTPError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    # Compute duration
    duration = 0.0
    info = sess.get("time") or {}
    if info.get("created") and info.get("updated"):
        try:
            t0 = int(info["created"]) / 1000.0
            t1 = int(info["updated"]) / 1000.0
            duration = max(0.0, t1 - t0)
        except (TypeError, ValueError):
            pass

    if args.json:
        print_summary(args.worker, args.session_id, messages, diff, duration, json_mode=True)
    else:
        print(f"[{args.worker}] session:  {args.session_id}")
        print(f"[{args.worker}] title:    {sess.get('title', '?')}")
        print(f"[{args.worker}] duration: {duration:.1f}s")
        print_summary(args.worker, args.session_id, messages, diff, duration, json_mode=False)
    return 0


def cmd_abort(args) -> int:
    """Abort a running session on a worker."""
    try:
        reg = load_registry()
        w = resolve_worker(reg, args.worker)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    port = w["port"]
    if abort_session(port, args.session_id):
        print(f"[{args.worker}] session {args.session_id} aborted")
        return 0
    print(f"error: failed to abort session {args.session_id}", file=sys.stderr)
    return 1


def cmd_list(args) -> int:
    """List sessions on a worker."""
    try:
        reg = load_registry()
        w = resolve_worker(reg, args.worker)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    port = w["port"]
    try:
        sessions = list_sessions(port)
    except httpx.HTTPError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    statuses = get_session_status_all(port)

    if not sessions:
        print(f"[{args.worker}] (no sessions)")
        return 0

    # Sort: active first, then most-recently-updated
    def sort_key(s):
        sid = s.get("id", "")
        is_active = sid in statuses
        t = (s.get("time") or {}).get("updated") or 0
        return (0 if is_active else 1, -int(t))

    sessions_sorted = sorted(sessions, key=sort_key)
    if args.limit and args.limit > 0:
        sessions_sorted = sessions_sorted[: args.limit]

    print(f"[{args.worker}] sessions (showing {len(sessions_sorted)} of {len(sessions)}):")
    print(f"  {'ID':<32}  {'STATUS':<8}  TITLE")
    print("  " + "-" * 80)
    for s in sessions_sorted:
        sid = s.get("id", "?")
        if sid in statuses:
            st_obj = statuses[sid]
            stype = (st_obj.get("type", "?") if isinstance(st_obj, dict) else "?")
        else:
            stype = "done"
        title = (s.get("title") or "")[:50]
        print(f"  {sid:<32}  {stype:<8}  {title}")
    return 0


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------

def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="dispatch",
        description="opencode fleet task dispatcher (P2: send prompts to workers)",
    )
    p.add_argument('--version', action='version', version=f'dispatch v{VERSION}')
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("run", help="dispatch a task to a worker (sync or async)")
    s.add_argument("worker", help="worker name (e.g. alpha)")
    s.add_argument("prompt", help="task prompt (quoted)")
    s.add_argument("--agent", default="build", help="agent name (default: build)")
    s.add_argument("--model", help="model override (provider/model)")
    s.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT,
        help=f"timeout in seconds (default: {DEFAULT_TIMEOUT})",
    )
    s.add_argument("--no-wait", action="store_true", help="dispatch and return immediately")
    s.add_argument("--json", action="store_true", help="emit final summary as JSON")
    s.add_argument("--dashboard", action="store_true", default=True,
        help="register worker & push output to dashboard (default: on; use --no-dashboard to disable)")
    s.add_argument("--no-dashboard", dest="dashboard", action="store_false", help="disable dashboard integration")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("follow", help="follow a session's events to completion")
    s.add_argument("worker", help="worker name")
    s.add_argument("session_id", help="session ID")
    s.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT,
        help=f"timeout in seconds (default: {DEFAULT_TIMEOUT})",
    )
    s.add_argument("--json", action="store_true", help="emit final summary as JSON")
    s.add_argument("--dashboard", action="store_true", default=True,
        help="register worker & push output to dashboard (default: on)")
    s.add_argument("--no-dashboard", dest="dashboard", action="store_false", help="disable dashboard integration")
    s.set_defaults(func=cmd_follow)

    s = sub.add_parser("status", help="get final result of a session (no SSE)")
    s.add_argument("worker", help="worker name")
    s.add_argument("session_id", help="session ID")
    s.add_argument("--json", action="store_true", help="JSON output")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("abort", help="abort a running session")
    s.add_argument("worker", help="worker name")
    s.add_argument("session_id", help="session ID")
    s.set_defaults(func=cmd_abort)

    s = sub.add_parser("list", help="list sessions on a worker")
    s.add_argument("worker", help="worker name")
    s.add_argument("--limit", "-n", type=int, default=20, help="max sessions to show (default: 20)")
    s.set_defaults(func=cmd_list)

    args = p.parse_args(argv)
    try:
        rc = args.func(args)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        rc = 1
    sys.exit(rc)


if __name__ == "__main__":
    sys.exit(main())
