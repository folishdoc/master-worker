@echo off
chcp 65001 >nul 2>&1
setlocal

:: ── opencode-manager.cmd ──
:: 从任意终端启动 Manager 模式（仪表盘 + sidecar + opencode --agent manager）
::
:: 用法:
::   opencode-manager                 完整 Manager TUI
::   opencode-manager -m "写个博客"    带上初始消息
::
:: 安装（可选——把本目录加到 PATH）:
::   把 D:\code\master-worker 加入 PATH 即可全局使用

set "WRAPPER=%~dp0opencode.ps1"

:: 检查 wrapper 存在
if not exist "%WRAPPER%" (
    echo [错误] 找不到 %WRAPPER%
    echo        请确认 opencode-manager.cmd 在 master-worker 项目目录中
    pause
    exit /b 1
)

:: 启动 PowerShell 运行 wrapper（manager 子命令）
powershell -NoProfile -ExecutionPolicy Bypass -File "%WRAPPER%" manager %*

exit /b %ERRORLEVEL%
