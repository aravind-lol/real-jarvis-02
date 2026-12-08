# Starts Jarvis at every login (per user, no admin). Remove with uninstall-autostart.ps1.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Jarvis.lnk'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = 'powershell.exe'; $s.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$root\start-jarvis.ps1`""; $s.WindowStyle = 7; $s.Save()
"Autostart installed: $lnk"
