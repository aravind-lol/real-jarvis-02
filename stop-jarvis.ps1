# Stops Jarvis, its voice helper and the orb wallpaper.
$me = $PID
$dir = [regex]::Escape((Split-Path -Leaf (Split-Path -Parent $MyInvocation.MyCommand.Path)))
Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $me -and $_.CommandLine -match "$dir[\/](jarvis\.py|wallpaper\.ps1)|jarvis-orb-edge|island_voice\.py.*47821" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
