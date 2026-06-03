# opencode-fleet

管理一组 `opencode serve` worker,派发任务,并提供可视化 Web 仪表盘。  
P1 = 生命周期管理, P2 = 任务派发, P3 = Web 仪表盘。

## 前置

- Python 3.10+(`httpx` 是唯一依赖)
- opencode 已安装(`npm i -g opencode-ai`)
- 设置密码环境变量(必填,不会自动生成):
  ```powershell
  $env:OPENCODE_FLEET_PASSWORD = "some-strong-value"
  ```

## 安装

```powershell
cd $env:USERPROFILE\.opencode-fleet
python -m pip install -r requirements.txt
```

---

## P1 — Worker 生命周期 (`fleet.py`)

### 启停

```powershell
# 启动 1 个 worker(默认名 alpha,端口 4097)
python fleet.py start

# 启动 3 个(自动用 alpha/beta/gamma 命名,端口 4097+)
python fleet.py start --count 3

# 指定名字 + 端口 + 项目目录 + 默认模型
python fleet.py start --name backend --port 5000 --cwd D:\code\myproject --model opencode/gpt-5-nano

# 查看
python fleet.py list
python fleet.py status alpha

# 停止
python fleet.py stop alpha
python fleet.py stop --all

# 重启(保留配置)
python fleet.py restart alpha

# 日志
python fleet.py logs alpha --tail 100
python fleet.py logs alpha --follow

# 全清(停 + 删注册表)
python fleet.py clean
```

### 配置文件

- `registry.json` — worker 注册表(自动生成,不要手改)
- `logs/<name>.log` — 每个 worker 的 stdout/stderr

### 验证 worker 健康

```powershell
curl -u opencode:$env:OPENCODE_FLEET_PASSWORD http://127.0.0.1:4097/global/health
# -> {"healthy":true,"version":"1.0.x"}
```

OpenAPI 文档:

```
http://127.0.0.1:4097/doc
```

---

## P3 — Web 仪表盘 (`dash.py`)

可视化查看所有 worker 状态、会话、实时日志。

```powershell
# 启动仪表盘(默认 :5000)
python dash.py

# 指定端口
python dash.py 8080
```

打开 http://127.0.0.1:5000 即可看到:

- 每个 worker 的卡片(健康状态🔴🟢、PID、运行时长)
- 实时活动日志(SSE 推送,每 3 秒更新)
- 停止 worker / 查看完整日志
- 自动检测新 worker

---

## P2 — 任务派发 (`dispatch.py`)

把"做什么"发给 worker,流式看它怎么做的,最后拉回结果。

### 子命令一览

| 子命令 | 用途 |
|---|---|
| `run` | 派发任务(默认 sync,带实时工具调用流;`--no-wait` 异步) |
| `follow` | 跟随后台 session 到完成 |
| `status` | 查已完成 session 的最终结果(纯 REST,不发 SSE) |
| `abort` | 中断运行中的 session |
| `list` | 列 worker 上的所有 session |

### 派发任务

```powershell
# sync 模式(默认):实时打印 worker 的工具调用,等完成,输出摘要
python dispatch.py run alpha "Use bash to run 'git log --oneline -3' and tell me the latest commit subject"

# async 模式:派完即返回 session_id,可以去做别的事
python dispatch.py run alpha "<long running task>" --no-wait
# -> {"session": "ses_xxx", "worker": "alpha", "no_wait": true}

# 异步时附带 follow
python dispatch.py follow alpha ses_xxx

# 指定 agent(默认 build)
python dispatch.py run alpha "Analyze the diff of HEAD~1" --agent plan

# 覆盖模型(provider/model 格式)
python dispatch.py run alpha "small change" --model opencode/gpt-5-nano

# 设置超时(默认 600s)
python dispatch.py run alpha "..." --timeout 120

# 结构化输出(给脚本消费)
python dispatch.py run alpha "..." --json
```

### 实时输出长这样

```
[alpha] session: ses_174a294f9ffeNHZyc0IRltM1Hz
[alpha] prompt:  Use bash to run 'git log --oneline -3' and tell me the most recent commit subject
[alpha] agent:   build
[alpha] → [bash] bash  git log --oneline -3
[alpha] ✓ [bash] bash  git log --oneline -3
[alpha] ── session idle (10.2s) ──
[alpha] ── summary (10.2s, 1 tool calls) ──
[alpha]   The most recent commit is `8e125f2`:
[alpha]   **"feat(dashboard): Switch time setting to mode toggle (normal/repeat mutually exclusive)"**
```

- `→` = 工具开始执行
- `✓` = 工具完成
- 实时输出走 **stderr**,摘要走 **stdout**(便于重定向)

### 并行多 worker

直接发起多个 `dispatch.py` 即可。**每个输出带 `[worker]` 前缀**,终端会交错显示,不会混:

```powershell
# PowerShell 里用 Start-Job 或 background
# 或者从主控 session(我)同时调用多个 bash 工具
python dispatch.py run alpha "..." &
python dispatch.py run beta "..." &
```

你看到的输出:

```
[alpha] session: ses_aaa
[beta]  session: ses_bbb
[alpha] → [read] src/foo.vue
[beta]  → [read] tests/foo.spec.ts
[alpha] ✓ [read] src/foo.vue
[beta]  ✓ [read] tests/foo.spec.ts
...
```

### 其他子命令

```powershell
# 看 worker 上所有 session
python dispatch.py list alpha --limit 20
# -> ID / STATUS (busy | idle | done) / TITLE

# 查一个 session 的最终结果
python dispatch.py status alpha ses_xxx --json

# 中断一个长任务
python dispatch.py abort alpha ses_xxx
```

### 在主控里怎么用(推荐模式)

你给我一个目标(自然语言)→ 我拆任务 → 我用 `bash` 工具并行调用 `dispatch.py` → 我汇总报告。

```powershell
# 我实际会做的事:
python dispatch.py run alpha "在 todolist-frontend/src/components/ 下找出所有 .vue 文件,用 1 句话总结 Dashboard.vue 的职责"
python dispatch.py run beta  "在 src/main/java/com/liuzeyu/todolist/module/task/ 下用 1 句话总结 TaskService 的核心方法"
```

---

## 阶段路线

- **P1** (已完成) — Worker 生命周期管理
- **P2** (已完成) — 任务派发器(sync / async / SSE 实时推送)
- **P3** (已隐式完成) — 主控(本会话)就是用 `bash` 调 `dispatch.py`
- **P4** — 自定义 agent(frontend-worker / backend-worker / test-runner 等角色定义)
- **P5** — 审计/备份(导出历史会话为 JSON / Markdown)

## 常见问题

**Q: worker 用什么模型?**
A: 默认跟随 opencode 全局配置(用 `opencode models` 查看)。`--model` 覆盖。

**Q: 关闭终端后 worker 会停吗?**
A: 当前实现用 `CREATE_NO_WINDOW` 启动,父进程退出后 worker 通常会继续运行(取决于 Windows 作业对象)。如需更强保证,可改为 `DETACHED_PROCESS`。

**Q: 端口被占怎么办?**
A: 脚本自动探测 4097~4116,跳过占用端口,直到找到空位。

**Q: worker 启动 30s 内没起来?**
A: 看 `logs/<name>.log`,大概率是 provider 鉴权失败或路径找不到。

**Q: 任务超时怎么办?**
A: 默认 600s,`--timeout` 调。超时后 dispatch.py 会终止 SSE 监听,但 worker 上的 session 可能还在跑——用 `list` 看 `busy`,用 `abort` 杀。

**Q: Ctrl+C 中断 dispatch.py 会怎样?**
A: 自动给 worker 发 `POST /abort`,session 立即终止。如果 dispatch.py 已经返回,你需要手动 `abort <worker> <session>`。

**Q: 怎么避免每个 worker 用同一个密码?**
A: 目前是共享密码(简单方案)。未来可以为每个 worker 生成独立随机密码,存到 `registry.json`。
