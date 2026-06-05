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
│         ├── uses .opencode/agents/manager.md          │
│         ├── uses .opencode/ROLE.md                    │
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
| `opencode.ps1` | Entry point. `manager` subcommand → starts dashboard + sidecar + `opencode --agent manager` |
| `dispatch.py` | REST API for dispatching tasks to worker agents (opencode serve) |
| `fleet.py` | Worker lifecycle management (spawn, monitor, kill) |
| `manager_sidecar.py` | Background process: registers this session with dash, sends heartbeats |
| `dash.py` | Web dashboard for monitoring fleet activity, groups, and task status |
| `.opencode/agents/manager.md` | Agent config (YAML frontmatter): makes "manager" appear in opencode Tab switcher |
| `.opencode/ROLE.md` | Full manager system prompt — the AI reads this at startup via `read` tool |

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

### Historical Note — PTY Proxy (deleted)

The original prototype used `terminal-proxy.py` + `mopencode.ps1` to wrap opencode in a PTY for MITM-style interception. This caused persistent TUI bugs (bytes vs str, ANSI buffer corruption, terminal state leak). Replaced entirely by native opencode Agent system — see Architecture above.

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

## State: June 2026 — Agent Integration Complete

### Done
- Restored `dispatch.py` and `fleet.py` from git `868f322`
- Created `.opencode/agents/manager.md` + `.opencode/ROLE.md`
- Rewrote `opencode.ps1 manager` — removed PTY, added `--agent manager`
- Simplified `manager_sidecar.py` to register/heartbeat only
- Deleted `terminal-proxy.py` and `mopencode.ps1`
- Refactored `dash.py` — removed terminal-proxy.py import/ref, removed spawn endpoint (501)
- Updated README.md and templates for new architecture
- Committed (`adcbbbc`): 14 files changed, 1531 insertions, 1257 deletions

### Next Steps (optional)
- Add worker agent configs (e.g. `.opencode/agents/implementer.md`) for direct `opencode --agent implementer`
- Clean up leftover test files: `_check*.py`, `run.cmd`, `serve.bat`, `setup-cli.ps1`
- End-to-end test: run `.\opencode.ps1 manager`, verify Tab switching and task dispatch

### Relevant Context
- opencode configs can live in `.opencode/` subdirectory or `opencode.json` in project root
- Agent definition format: YAML frontmatter in `.md` files under `.opencode/agents/`
- Permission model: `allow` / `ask` / `deny` per tool, with glob patterns for bash
- `opencode agent create` exists but uses LLM generation (unreliable); manual `.md` file is preferred
