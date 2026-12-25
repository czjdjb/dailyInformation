<#
.SYNOPSIS
    阶段 3 预置：注册零黑窗 Windows 任务计划程序，按设定时间每日运行本地采集（0 AI 额度消耗、0 常驻进程）。
.DESCRIPTION
    默认不会自动运行，仅在你明确确认时间和权限后手动执行。
    全程使用 pythonw.exe 启动 run_silent.pyw，不弹出命令行黑窗，受内置三级内存安全阀保护且禁止写入 C 盘。
#>
param(
    [string]$TaskName = "PersonalIntelDailyCollect",
    [string]$Time = "08:00",
    [ValidateSet("public", "all", "social")]
    [string]$Only = "all",
    [string]$PythonW = "D:\chatgpt\local-tools\runtime\python-env\Scripts\pythonw.exe",
    [string]$ProjectDir = "D:\dailyInformation\code",
    [switch]$WhatIf
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $PythonW)) {
    throw "未找到 pythonw.exe: $PythonW"
}
$silentEntry = Join-Path $ProjectDir "run_silent.pyw"
if (-not (Test-Path $silentEntry)) {
    throw "未找到静默入口脚本: $silentEntry"
}

$argsList = "-B `"$silentEntry`" collect --mode live --only $Only"
Write-Host "任务名称: $TaskName"
Write-Host "触发时间: 每日 $Time (本地时区 Asia/Shanghai)"
Write-Host "执行命令: $PythonW $argsList"
Write-Host "工作目录: $ProjectDir"

if ($WhatIf) {
    Write-Host "[WhatIf] 仅预览，未注册任何系统计划任务。"
    exit 0
}

$action = New-ScheduledTaskAction -Execute $PythonW -Argument $argsList -WorkingDirectory $ProjectDir
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "个人情报系统每日零黑窗只读采集（不写入 C 盘，含内存安全阀）" `
    -Force | Out-Null

Write-Host "已成功注册零黑窗定时任务: $TaskName"
