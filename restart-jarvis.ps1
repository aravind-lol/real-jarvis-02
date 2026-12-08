# Restarts Jarvis: stops it, then starts it again.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
& "$root\stop-jarvis.ps1"
Start-Sleep -Milliseconds 800
& "$root\start-jarvis.ps1"
