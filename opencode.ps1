    #!/usr/bin/env pwsh
$ProjectRoot = Split-Path $MyInvocation.MyCommand.Definition -Parent
try {
    # 必须避开本项目自己的 opencode.cmd / opencode.ps1，直接找 npm 全局的真实 exe
    $NpmGlobal = (npm config get prefix 2>$null)
    if (-not $NpmGlobal) { $NpmGlobal = "$env:APPDATA\npm" }
    $NpmOpex = Join-Path $NpmGlobal "node_modules\opencode-ai\bin\opencode.exe"
    if (Test-Path $NpmOpex) {
        $RealOpencode = $NpmOpex
    } else {
        # 回退：从 PATH 中排除本项目目录后查找
        $AllCmds = @(Get-Command opencode -All -ErrorAction Stop)
        $RealOpencode = ($AllCmds | Where-Object { $_.Source -notmatch "^$([regex]::Escape($ProjectRoot))" } | Select-Object -First 1).Source
    }
} catch {
    Write-Host "错误: 找不到 opencode 命令，请确认已安装: npm install -g opencode-ai" -ForegroundColor Red
    exit 1
}

# ──────────────────────────────────────────────
# Fleet password — 用于 fleet.py / dispatch.py 认证
# ──────────────────────────────────────────────
if (-not $env:OPENCODE_FLEET_PASSWORD) {
    $chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    $env:OPENCODE_FLEET_PASSWORD = -join (1..24 | ForEach-Object { $chars[(Get-Random -Maximum $chars.Length)] })
    Write-Host "生成随机 FLEET_PASSWORD: $env:OPENCODE_FLEET_PASSWORD" -ForegroundColor Yellow
}
if (-not $env:OPENCODE_SERVER_PASSWORD) {
    $env:OPENCODE_SERVER_PASSWORD = $env:OPENCODE_FLEET_PASSWORD
}

# ──────────────────────────────────────────────
# manager subcommand — 启动管理 Agent
# ──────────────────────────────────────────────
$isManagerMode = $false
$extraArgs = @()
if ($args.Count -gt 0 -and $args[0] -eq "manager") {
    $isManagerMode = $true
    $i = 1
    while ($i -lt $args.Count) {
        $extraArgs += $args[$i]
        $i++
    }
} else {
    $agentIdx = [array]::IndexOf($args, "--agent")
    if ($agentIdx -ge 0 -and $agentIdx + 1 -lt $args.Count -and $args[$agentIdx + 1] -eq "manager") {
        $isManagerMode = $true
        $i = 0
        while ($i -lt $args.Count) {
            if ($i -eq $agentIdx) { $i += 2; continue }
            $extraArgs += $args[$i]
            $i++
        }
    }
}
if ($isManagerMode) {
    $DashboardUrl = "http://127.0.0.1:5000"
    $DashPid = $null
    $SidecarPid = $null
    $logDir = Join-Path $ProjectRoot "logs"
    if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }

    Write-Host "[opencode] 🌐 仪表盘: $DashboardUrl" -ForegroundColor Cyan

    function Test-Dashboard {
        try {
            $r = Invoke-WebRequest -Uri "$DashboardUrl/api/terminals" -UseBasicParsing -TimeoutSec 2
            return $r.StatusCode -eq 200
        } catch { return $false }
    }

    # 1. 启动仪表盘（如未运行）
    if (-not (Test-Dashboard)) {
        Write-Host "[opencode] 启动仪表盘..." -ForegroundColor DarkGray
        $logFile = Join-Path $logDir "dashboard.log"
        $dashProc = Start-Process -FilePath python -ArgumentList @((Join-Path $ProjectRoot "dash.py")) -WindowStyle Hidden -PassThru -RedirectStandardOutput $logFile -RedirectStandardError "${logFile}.err"
        $DashPid = $dashProc.Id
        $ready = $false
        for ($i = 0; $i -lt 8; $i++) {
            Start-Sleep -Seconds 1
            if (Test-Dashboard) { $ready = $true; break }
        }
        if (-not $ready) {
            Write-Host "[opencode] 错误: 仪表盘启动超时" -ForegroundColor Red
            if ($DashPid) { Stop-Process -Id $DashPid -Force -ErrorAction SilentlyContinue }
            exit 1
        }
        Write-Host "[opencode] 仪表盘已就绪 (http://127.0.0.1:5000)" -ForegroundColor Green
        $DashPid | Out-File (Join-Path $ProjectRoot ".manager_dash.pid")
    }

    # 2. 确保 agent 配置存在
    $agentDir = Join-Path $ProjectRoot ".opencode\agents"
    $agentFile = Join-Path $agentDir "manager.md"
    $roleFile = Join-Path $ProjectRoot ".opencode\ROLE.md"
    if (-not (Test-Path $agentFile) -or -not (Test-Path $roleFile)) {
        Write-Host "[opencode] 错误: 缺少 agent 配置文件，请确认 .opencode/ 目录完整" -ForegroundColor Red
        exit 1
    }

    $env:OPENCODE_TERMINAL_NAME = "opencode-$PID"

    # 3. 启动 sidecar（注册 + 心跳）
    Write-Host "[opencode] 启动 sidecar..." -ForegroundColor DarkGray
    $sidecarLogFile = Join-Path $logDir "sidecar.log"
    $sidecarErrFile = Join-Path $logDir "sidecar.log.err"
    $sidecarProc = Start-Process -FilePath python -WindowStyle Hidden -PassThru -ArgumentList @(
        (Join-Path $ProjectRoot "manager_sidecar.py"),
        "--dashboard", $DashboardUrl,
        "--name", "opencode-$PID",
        "--parent-pid", $PID
    ) -RedirectStandardOutput $sidecarLogFile -RedirectStandardError $sidecarErrFile
    $SidecarPid = $sidecarProc.Id

    # 4. 运行 opencode --agent manager（无 PTY，直接启动）
    Write-Host "[opencode] 启动管理 agent..." -ForegroundColor DarkGray
    try {
        if ($extraArgs.Count -gt 0) {
            & $RealOpencode $ProjectRoot $extraArgs --agent manager
        } else {
            & $RealOpencode $ProjectRoot --agent manager
        }
    } finally {
        # 5. 清理
        Write-Host "[opencode] 清理..." -ForegroundColor DarkGray
        # 注销（通过一个独立的 sidecar 实例发送注销请求）
        & python (Join-Path $ProjectRoot "manager_sidecar.py") --unregister --dashboard $DashboardUrl 2>$null
        # 停止 sidecar 进程
        if ($SidecarPid) { Stop-Process -Id $SidecarPid -Force -ErrorAction SilentlyContinue }
        # 停止仪表盘（仅当由本脚本启动时）
        if ($DashPid) { Stop-Process -Id $DashPid -Force -ErrorAction SilentlyContinue }
        $pidFilePath = Join-Path $ProjectRoot ".manager_dash.pid"
        if (Test-Path $pidFilePath) { Remove-Item $pidFilePath -Force }
        Write-Host "[opencode] 已退出" -ForegroundColor DarkGray
    }
    exit
}

# ──────────────────────────────────────────────
# 默认：透传至 opencode，同时注册终端
# ──────────────────────────────────────────────
if (-not (Test-Path $RealOpencode)) {
    Write-Host "错误: 找不到 opencode ($RealOpencode)" -ForegroundColor Red
    Write-Host "请确认已安装: npm install -g opencode-ai" -ForegroundColor Yellow
    exit 1
}

# 尝试注册终端（仅当仪表盘已在运行）
$logDir = Join-Path $ProjectRoot "logs"
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }

$sidecarProc = $null
try {
    $client = New-Object System.Net.Sockets.TcpClient
    $client.ConnectAsync('127.0.0.1', 5000).Wait(2000) | Out-Null
    if ($client.Connected) {
        $client.Close()
        $sidecarProc = Start-Process -FilePath python -WindowStyle Hidden -PassThru -ArgumentList @(
            (Join-Path $ProjectRoot "manager_sidecar.py"),
            "--dashboard", "http://127.0.0.1:5000",
            "--name", "opencode-$PID",
            "--parent-pid", $PID
        )
    } else { $client.Close() }
} catch {}

# 如果用户在其他目录运行 opencode，自动指定项目路径让 opencode 找到 .opencode/ 配置
$opencodeArgs = @($args)

$env:OPENCODE_TERMINAL_NAME = "opencode-$PID"

try {
    if ($MyInvocation.ExpectingInput) {
        $input | & $RealOpencode $opencodeArgs
    } else {
        & $RealOpencode $opencodeArgs
    }
} finally {
    if ($sidecarProc) {
        # 注销并清理 sidecar
        $null = & python (Join-Path $ProjectRoot "manager_sidecar.py") --unregister --dashboard http://127.0.0.1:5000 --name "opencode-$PID" 2>$null
        Stop-Process -Id $sidecarProc.Id -Force -ErrorAction SilentlyContinue
    }
}
exit $LASTEXITCODE
