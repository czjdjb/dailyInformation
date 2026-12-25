<#
.SYNOPSIS
    卸载个人情报系统 Windows 定时任务。
#>
param(
    [string]$TaskName = "PersonalIntelDailyCollect"
)

$ErrorActionPreference = "Stop"
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -eq $existing) {
    Write-Host "未发现定时任务: $TaskName（无需卸载）"
    exit 0
}
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "已卸载定时任务: $TaskName"
