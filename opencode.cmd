@echo off
chcp 65001 >nul 2>&1
setlocal enabledelayedexpansion

:: opencode.cmd — 入口拦截器
:: 优先级高于 npm 全局的 opencode.exe（本项目目录在 PATH 最前面）。
:: 所有 opencode 调用都会先经过此文件，再由 opencode.ps1 转发给真实二进制。
::
:: 子命令:
::   opencode                → 正常 TUI（同时自动注册终端到仪表盘）
::   opencode manager        → 启动管理者 TUI（仪表盘 + sidecar + --agent manager）
::   opencode --agent X      → 原样透传

set "WRAPPER=%~dp0opencode.ps1"

set "PID_FILE=%~dp0.manager_dash.pid"
if exist "%PID_FILE%" (
    set /p OLD_PID=<"%PID_FILE%"
    if defined OLD_PID (
        tasklist /FI "PID eq !OLD_PID!" 2>nul | find "!OLD_PID!" >nul
        if not errorlevel 1 (
            echo [opencode] 检测到已运行的仪表盘 ^(PID: !OLD_PID!^)，跳过启动
            exit /b 0
        )
    )
)

if not exist "%WRAPPER%" (
    echo [错误] 找不到 %WRAPPER%
    echo        请确认 opencode.cmd 在 master-worker 项目目录中
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%WRAPPER%" %*

exit /b %ERRORLEVEL%
