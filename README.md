# opencode-fleet

基于 [opencode](https://opencode.ai) Agent 机制的多 AI 开发团队管理系统。

**核心思路**：利用 opencode 的 Agent 系统注册一个 "manager" agent，Tab 键可在 TUI 中与 `build`、`plan` 并列切换。Manager AI 读取 `ROLE.md` 中的系统提示，通过 `dispatch.py` 向 worker 派发任务，并在 `dash.py` 仪表盘中可视化展示所有终端的状态。

## 架构

```
opencode TUI (Tab: build / plan / manager / ...)
       │
       ▼  (manager tab)
  AI reads .opencode/ROLE.md
       │
       ├── bash: python dispatch.py run <worker> "<task>"
       ├── bash: python fleet.py list
       └── manager_sidecar.py (后台注册 + 心跳 → dash.py)
              │
              ▼
         dash.py Web 仪表盘
         (可视化管理终端、分组、任务)
```

## 快速开始

```powershell
# 启动管理者模式
.\opencode.ps1 manager

# 这会：
# 1. 启动 Web 仪表盘（如未运行） → http://127.0.0.1:5000
# 2. 启动 sidecar（注册 + 心跳）
# 3. 运行 opencode --agent manager（自动切换到 manager Tab）
# 4. 退出时自动清理
```

## Agent 配置

- `.opencode/agents/manager.md` — Agent 定义（YAML frontmatter）
- `.opencode/ROLE.md` — Manager 系统提示词（AI 启动时通过 `read` 工具读取）

## Worker 管理

Worker 使用 `opencode serve` 模式运行，由 `fleet.py` 管理生命周期：

```powershell
# 启动 worker
python fleet.py start --name alpha --port 4097

# 查看 worker
python fleet.py list

# 停止 worker
python fleet.py stop alpha
```

## 任务派发

```powershell
# 同步派发（实时查看执行过程）
python dispatch.py run alpha "分析项目的代码结构"

# 异步派发（立即返回）
python dispatch.py run alpha "重构 Service 层" --no-wait

# 查看 worker 会话
python dispatch.py list alpha
```

## 文件说明

| 文件 | 用途 |
|------|------|
| `opencode.ps1` | 入口点。`manager` 子命令 → 启动仪表盘 + sidecar + `opencode --agent manager` |
| `dispatch.py` | 任务派发 REST 客户端（向 opencode serve worker 派发任务） |
| `fleet.py` | Worker 生命周期管理（启动、监控、停止） |
| `manager_sidecar.py` | 后台进程：注册当前终端到仪表盘，发送心跳 |
| `dash.py` | Web 仪表盘：可视化监控终端、分组和任务状态 |
| `.opencode/agents/manager.md` | Manager Agent 定义 |
| `.opencode/ROLE.md` | Manager 系统提示词 |

## 仪表盘

访问 http://127.0.0.1:5000 可看到：
- 所有终端（manager + worker）实时状态
- 分组管理
- 任务看板
- 每个终端的实时输出流
