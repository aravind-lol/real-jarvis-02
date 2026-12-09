# Stops the JARVIS Zero backend.
Get-NetTCPConnection -LocalPort 8600 -State Listen -ErrorAction SilentlyContinue |
  ForEach-Object { Stop-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue }
Write-Host "Spidey stopped."
