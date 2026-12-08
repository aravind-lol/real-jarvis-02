# Starts Jarvis (voice + brain) and the orb wallpaper. Stop with stop-jarvis.ps1.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = "$env:LOCALAPPDATA\Programs\Python\Python312\pythonw.exe"
if (-not (Test-Path $py)) { $py = (Get-Command pythonw -ErrorAction Stop).Source }
$up = $false; try { Invoke-WebRequest -UseBasicParsing http://127.0.0.1:47820/state -TimeoutSec 2 | Out-Null; $up = $true } catch {}
if (-not $up) { Start-Process $py -ArgumentList "`"$root\jarvis.py`"" -WorkingDirectory $root -WindowStyle Hidden
  # Wait only until the orb's page server answers (not a fixed 2 s), so the orb loads as soon as it can.
  for ($i = 0; $i -lt 40; $i++) { try { Invoke-WebRequest -UseBasicParsing http://127.0.0.1:47820/state -TimeoutSec 1 | Out-Null; break } catch { Start-Sleep -Milliseconds 250 } } }
Start-Process powershell -ArgumentList "-NoProfile","-WindowStyle","Hidden","-ExecutionPolicy","Bypass","-File","`"$root\wallpaper-embed.ps1`"" -WindowStyle Hidden
