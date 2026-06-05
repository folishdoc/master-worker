#!/usr/bin/env pwsh
$ProjectRoot = Split-Path $MyInvocation.MyCommand.Definition -Parent
$RealOpencode = "$env:APPDATA\npm\node_modules\opencode-ai\bin\opencode.exe"

# ──────────────────────────────────────────────
# manager subcommand — 启动管理 Agent
# ──────────────────────────────────────────────
if ($args.Count -gt 0 -and $args[0] -eq "manager") {
    $extraArgs = @()
    $i = 1
    while ($i -lt $args.Count) {
        $extraArgs += $args[$i]
        $i++
    }
    $DashboardUrl = "http://127.0.0.1:5000"
    $DashPid = $null
    $SidecarPid = $null

    function Test-Dashboard {
        try {
            $r = Invoke-WebRequest -Uri "$DashboardUrl/api/terminals" -UseBasicParsing -TimeoutSec 2
            return $r.StatusCode -eq 200
        } catch { return $false }
    }

    # 1. 启动仪表盘（如未运行）
    if (-not (Test-Dashboard)) {
        Write-Host "[opencode] 启动仪表盘..." -ForegroundColor DarkGray
        $logDir = Join-Path $ProjectRoot "logs"
        if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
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
    }

    # 2. 确保 agent 配置存在
    $agentDir = Join-Path $ProjectRoot ".opencode\agents"
    $agentFile = Join-Path $agentDir "manager.md"
    $roleFile = Join-Path $ProjectRoot ".opencode\ROLE.md"
    if (-not (Test-Path $agentFile) -or -not (Test-Path $roleFile)) {
        Write-Host "[opencode] 错误: 缺少 agent 配置文件，请确认 .opencode/ 目录完整" -ForegroundColor Red
        exit 1
    }

    # 3. 启动 sidecar（注册 + 心跳）
    Write-Host "[opencode] 启动 sidecar..." -ForegroundColor DarkGray
    $sidecarProc = Start-Process -FilePath python -WindowStyle Hidden -PassThru -ArgumentList @(
        (Join-Path $ProjectRoot "manager_sidecar.py"),
        "--dashboard", $DashboardUrl
    )
    $SidecarPid = $sidecarProc.Id
    Start-Sleep -Seconds 1

    # 4. 运行 opencode --agent manager（无 PTY，直接启动）
    Write-Host "[opencode] 启动管理 agent..." -ForegroundColor DarkGray
    try {
        if ($extraArgs.Count -gt 0) {
            & $RealOpencode $extraArgs --agent manager
        } else {
            & $RealOpencode --agent manager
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
        Write-Host "[opencode] 已退出" -ForegroundColor DarkGray
    }
    exit
}

# ──────────────────────────────────────────────
# 默认：透传至 opencode
# ──────────────────────────────────────────────
if (-not (Test-Path $RealOpencode)) {
    Write-Host "错误: 找不到 opencode ($RealOpencode)" -ForegroundColor Red
    Write-Host "请确认已安装: npm install -g opencode-ai" -ForegroundColor Yellow
    exit 1
}
if ($MyInvocation.ExpectingInput) {
    $input | & $RealOpencode $args
} else {
    & $RealOpencode $args
}
exit $LASTEXITCODE
