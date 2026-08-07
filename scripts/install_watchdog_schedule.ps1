<#
.SYNOPSIS
    注册 model-optimize-loop 心跳 watchdog 的每 30 分钟调度任务（Windows 任务计划）。

.DESCRIPTION
    每 30min 触发一次 `python -m orchestration.watchdog --framework-root <root> --interval-h 0.5`。
    watchdog 为一次性执行（不常驻）：读 state/restart_spec.json → 健康检查 →
    不健康则定位原因并自动重启训练进程 → 记审计日志。低预算、无 LLM。

    用法（PowerShell，管理员权限非必需——用户级任务即可）：
      powershell -ExecutionPolicy Bypass -File scripts/install_watchdog_schedule.ps1

    验证：
      Get-ScheduledTask -TaskName "moll-watchdog"
      Start-ScheduledTask -TaskName "moll-watchdog"   # 手动触发一次
      Get-ScheduledTaskInfo -TaskName "moll-watchdog" # 看 LastRunTime / LastTaskResult

.PARAMETER TaskName
    任务名，默认 moll-watchdog。

.PARAMETER IntervalMinutes
    触发间隔（分钟），默认 30（=0.5h）。

.PARAMETER FrameworkRoot
    框架根目录（默认本脚本所在目录的上一级 = 仓库根）。

.NOTES
    等价 schtasks 命令（如需 CLI 而非 GUI/Register-ScheduledTask）：
      schtasks /Create /TN "moll-watchdog" /SC MINUTE /MO 30 ^
               /TR "\"D:\python\python.exe\" -m orchestration.watchdog --framework-root D:\codesforOpenCode\model-optimize-loop --interval-h 0.5" ^
               /F

    等价 Linux cron（未来 ssh 后端场景）：
      # crontab -e
      */30 * * * * cd /mnt/d/codesforOpenCode/model-optimize-loop && \
        /usr/bin/python3 -m orchestration.watchdog --framework-root . --interval-h 0.5 >> logs/watchdog.log 2>&1
#>

param(
    [string]$TaskName = "moll-watchdog",
    [int]$IntervalMinutes = 30,
    [string]$FrameworkRoot = ""
)

$ErrorActionPreference = "Stop"

# 解析框架根（默认取本脚本目录上一级）
if (-not $FrameworkRoot) {
    $FrameworkRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}
if (-not (Test-Path (Join-Path $FrameworkRoot "orchestration\watchdog.py"))) {
    Write-Error "framework-root 下找不到 orchestration\watchdog.py: $FrameworkRoot"
    exit 1
}

# 定位 python 可执行文件
$pythonExe = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $pythonExe) {
    $pythonExe = "python"  # 让调度器走 PATH
}

$action = New-ScheduledTaskAction `
    -Execute $pythonExe `
    -Argument "-m orchestration.watchdog --framework-root `"$FrameworkRoot`" --interval-h $($IntervalMinutes/60.0)" `
    -WorkingDirectory $FrameworkRoot

$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
# Repetition 需要指定 Duration；用 Indefinitely 表达无限重复
$trigger.Repetition.Duration = ([TimeSpan]::MaxValue)

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Description "model-optimize-loop watchdog: every $IntervalMinutes min check & restart training" -Force | Out-Null

Write-Host "[OK] 已注册任务: $TaskName"
Write-Host "  框架根: $FrameworkRoot"
Write-Host "  间隔:   $IntervalMinutes 分钟"
Write-Host "  Python: $pythonExe"
Write-Host ""
Write-Host "  验证: Get-ScheduledTask -TaskName $TaskName"
Write-Host "  手动: Start-ScheduledTask -TaskName $TaskName"
