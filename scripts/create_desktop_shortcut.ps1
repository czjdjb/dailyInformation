<#
.SYNOPSIS
    按需在桌面创建指向 D:\dailyInformation\每日报告 的快捷方式（.lnk），不向 C 盘写入任何项目或数据文件。
#>
param(
    [string]$TargetDir = "D:\dailyInformation\每日报告",
    [string]$ShortcutName = "每日情报报告.lnk"
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path $TargetDir)) {
    throw "目标报告目录不存在: $TargetDir"
}

$desktop = [Environment]::GetFolderPath("Desktop")
$lnkPath = Join-Path $desktop $ShortcutName
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($lnkPath)
$shortcut.TargetPath = $TargetDir
$shortcut.Description = "直达 D 盘每日情报报告（汇总信息与生成报告）"
$shortcut.Save()

Write-Host "已创建桌面快捷方式: $lnkPath -> $TargetDir"
