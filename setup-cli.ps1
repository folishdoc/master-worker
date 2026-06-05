# setup-cli.ps1 将此项目添加到 PATH，使 opencode-manager 全局可用
#
# 注意: 不使用 opencode 做命令名，因为 npm 全局安装的 opencode.exe 优先级高于 .ps1
# 改用 opencode-manager.cmd（.cmd 与 .exe 优先级相同），避免冲突

$TargetDir = Split-Path $MyInvocation.MyCommand.Definition -Parent
$pathType = [EnvironmentVariableTarget]::User
$currentPath = [Environment]::GetEnvironmentVariable("Path", $pathType)
$entries = $currentPath -split ';' | ForEach-Object { $_.TrimEnd('\') }
if ($entries -contains $TargetDir) {
    Write-Host "[setup] $TargetDir 已在 PATH 中" -ForegroundColor Green
} else {
    $newPath = "$TargetDir;$currentPath"
    [Environment]::SetEnvironmentVariable("Path", $newPath, $pathType)
    Write-Host "[setup] 已添加 $TargetDir 到用户 PATH 最前面" -ForegroundColor Green
}
Write-Host ""
Write-Host "安装完成！请重启终端，或运行以下命令使 PATH 生效:" -ForegroundColor Green
Write-Host "    `$env:Path = [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + [Environment]::GetEnvironmentVariable('Path', 'Machine')" -ForegroundColor Cyan
Write-Host ""
Write-Host "之后在任何目录下运行:   opencode-manager" -ForegroundColor White
Write-Host "                       opencode-manager -m '写个博客'" -ForegroundColor DarkGray