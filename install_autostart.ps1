# Автозапуск бота 24/7 на Windows: задача планировщика при входе в систему,
# перезапуск при сбоях, без окна консоли. Запускать из папки проекта.
$dir = $PSScriptRoot
$pyw = Join-Path (Split-Path (Get-Command python).Source) 'pythonw.exe'
$action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$dir\runner.pyw`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew -StartWhenAvailable
Register-ScheduledTask -TaskName "IsadaMusicBot" -Action $action -Trigger $trigger -Settings $settings `
    -Description "Telegram music bot (24/7)" -Force | Out-Null
Start-ScheduledTask -TaskName "IsadaMusicBot"
Write-Host "Готово: бот запущен и будет стартовать при каждом входе в Windows."
