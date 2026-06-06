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

## Lessons Learned — 2026-06-06

### ⚠️ dispatch.py 的 prompt 不能包含类参数文本

**事故**：prompt 中包含 `-UseBasicParsing -TimeoutSec 2` 等文字时，被 dispatch.py 的 argparse 误解析为自己的参数。
**根因**：dispatch.py 用 `argparse` 解析命令行。prompt 是 position argument，但如果其中包含 `-` 开头的 token，会被当成 flags。

**正确做法**：
```powershell
# ❌ 错误：直接传多行 prompt（参数解析会出错）
python dispatch.py run beta "请修复… -UseBasicParsing -TimeoutSec 2"

# ✅ 正确：写入文件再传
$prompt = Get-Content -Path "_task.txt" -Raw -Encoding utf8
python dispatch.py run beta $prompt --agent build --timeout 120
```

### ⚠️ worker 创建后需要几秒就绪才能接收任务

**事故**：`fleet.py start --count 3` 完成后立即并行 `dispatch.py run` 给两个 worker，出现 `failed to create session: timed out`。
**根因**：刚启动的 `opencode serve` 进程还需要几秒完成初始化（加载模型配置、启动 HTTP 服务），此时发送请求会超时。

**正确做法**：创建 worker 后先等 3-5 秒再派发，或者先用 `fleet.py list` 确认 status 为 `healthy`。

### ⚠️ 同一个文件的修改必须合并为一个任务

**事故**：把 `opencode.ps1` 的 Bug 1（路径覆盖）和 Bug 2（启动优化）分给了两个 worker — 幸好及时意识到冲突，改为同一个 worker 处理。
**根因**：两个 worker 同时编辑同一个文件，后完成的会覆盖先完成的修改。

**正确做法**：按**文件**拆分任务，而不是按"功能"拆分。同一个文件的所有修改交给同一个 worker。

### ⚠️ PowerShell 传参的引号陷阱

**事故**：在 PowerShell 中直接 `dispatch.py run beta "多行文本"`，嵌套引号和特殊字符导致解析错误。
**根因**：PowerShell 的命令行参数传递有复杂的转义规则，尤其是嵌套双引号和反引号。

**正确做法**：复杂的 prompt 先写入 UTF-8 文件，再 `Get-Content -Raw` 读取后作为变量传递。

### ⚠️ 创建 worker 时务必指定 --cwd

**事故**：`fleet.py start --count 3` 默认 cwd 是 `D:\code\todolist`，worker 的工作目录不对。
**根因**：`fleet.py` 的 `DEFAULT_CWD` 硬编码为 `D:\code\todolist`。

**正确做法**：始终 `python fleet.py start --count N --cwd .` （`.` 表示当前项目目录）。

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
