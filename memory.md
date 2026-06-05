# Project Memory — opencode-fleet

## Overview

**opencode-fleet** (project dir: `D:\code\master-worker`) is a multi-agent task dispatching system built on top of [opencode](https://opencode.ai). It manages a fleet of AI worker agents that execute tasks in parallel, coordinated by a "manager" agent and overseen via a web dashboard.

## Architecture

```
┌─────────────────────────────────────────────────────┐
│  opencode TUI  (Tab: build / plan / manager / ...)  │
│         │                                            │
│         ▼ launches                                   │
│  opencode.ps1 manager                                │
│         │                                            │
│         ├── creates .opencode/agents/manager.md      │
│         ├── creates .opencode/ROLE.md (if missing)   │
│         ├── starts manager_sidecar.py (heartbeat)    │
│         └── runs opencode --agent manager            │
│               │                                      │
│   ┌───────────┴───────────┐                          │
│   ▼                       ▼                          │
│  AI reads ROLE.md    AI dispatches via bash:          │
│  (manager prompt)    python dispatch.py run ...       │
│                           │                           │
│                     ┌─────┴─────┐                     │
│                     ▼           ▼                     │
│               dispatch.py    fleet.py                 │
│               (REST API)     (lifecycle mgmt)         │
│                     │           │                     │
│                     └─────┬─────┘                     │
│                           ▼                           │
│                    worker agents                       │
│                    (AI subagents)                      │
│                           │                           │
│                           ▼                           │
│                    manager_sidecar.py                  │
│                    (register/heartbeat)                │
│                           │                           │
│                           ▼                           │
│                    dash.py (web dashboard)             │
│                    + logs/ + terminals.json            │
└─────────────────────────────────────────────────────┘
```

## Core Files

| File | Purpose |
|------|---------|
| `opencode.ps1` | Entry point. `manager` subcommand → creates agent config + starts sidecar + launches opencode |
| `dispatch.py` | REST API for dispatching tasks to worker agents |
| `fleet.py` | Worker lifecycle management (spawn, monitor, kill) |
| `manager_sidecar.py` | Background process: registers this session with dash, sends heartbeats |
| `dash.py` | Web dashboard for monitoring fleet activity and task status |
| `mopencode.ps1` | **TO BE DELETED** — old PTY-based launcher, replaced by `opencode.ps1 manager` + agent |
| `terminal-proxy.py` | **TO BE DELETED** — old PTY proxy, replaced by direct opencode + agent system |
| `.opencode/agents/manager.md` | Agent config: makes "manager" appear in opencode Tab switcher |
| `.opencode/ROLE.md` | Full manager system prompt — the AI reads this at startup |

## Key Decisions

### Problem We Solved
The original approach used a **PTY wrapper** (`terminal-proxy.py` + `mopencode.ps1`) to intercept AI output and dispatch to workers. This caused persistent TUI bugs:
- `thread_read_pty` split on `\n` only → ANSI sequences stuck in buffer → TUI invisible
- `thread_read_stdin` used `msvcrt.getch()` (bytes) instead of `getwch()` (str) → stdin broken
- Terminal state corruption on exit

### Solution: opencode Agent Integration
Instead of a PTY wrapper, we:
1. Register a **"manager" agent** via `.opencode/agents/manager.md`
2. The agent appears in opencode's **Tab key switcher** alongside `build`, `plan`, etc.
3. AI reads its role prompt from `.opencode/ROLE.md` via the `read` tool
4. Task dispatching happens via `bash` tool: `python dispatch.py run <worker> "<task>"`
5. No output interception needed — opencode handles the TUI natively

### Bug Fixes Applied (terminal-proxy.py — now slated for deletion)

| Bug | Fix |
|-----|-----|
| **A**: getch returns bytes, gets writable str | `msvcrt.getch()` → `msvcrt.getwch()` + special key translation |
| **B**: stderr redirect overwrites stdout log | `2>` to `$logFile.err` instead of same file |
| **C**: task timeout too short | 60s → 300s |
| **D**: ANSI split corrupts TUI | Periodic flush detects incomplete ANSI at tail |

## Important Commands

```powershell
# Launch fleet manager mode
.\opencode.ps1 manager

# List available opencode agents
opencode agent list

# Debug opencode config
opencode debug config
opencode debug agent manager

# Check git log for restore
git log --oneline -20
git show 868f322:dispatch.py > dispatch.py
git show 868f322:fleet.py > fleet.py
```

## State: June 2026

### To Do
1. ✅ Restore `dispatch.py` and `fleet.py` from git `868f322`
2. ✅ Create `.opencode/agents/manager.md`
3. ✅ Create `.opencode/ROLE.md`
4. ✅ Rewrite `opencode.ps1 manager` — remove PTY, add agent creation + `--agent manager`
5. ✅ Simplify `manager_sidecar.py` — already clean (register/heartbeat only)
6. ✅ Delete `terminal-proxy.py` and `mopencode.ps1`
7. ✅ Update README.md — describe new agent-based architecture

### Relevant Context
- opencode configs can live in `.opencode/` subdirectory or `opencode.json` in project root
- Agent definition format: YAML frontmatter in `.md` files under `.opencode/agents/`
- Permission model: `allow` / `ask` / `deny` per tool, with glob patterns for bash
- `opencode agent create` exists but uses LLM generation (unreliable); manual `.md` file is preferred
