# Stops the JARVIS Zero backend.
Get-NetTCPConnection -LocalPort 8600 -State Listen -ErrorAction SilentlyContinue |
  ForEach-Object { Stop-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue }
# MausBot's window back as it was if a call had it parked in the corner (the call itself is left running).
if (Test-Path (Join-Path $env:TEMP "spidey-mausbot-window.json")) {
  & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "backend\jarvis\mausbot_call.ps1") -Action restore | Out-Null
}
Write-Host "Spidey stopped."
