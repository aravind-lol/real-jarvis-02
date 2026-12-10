# Ctrl+Alt+Shift+J: starts Spidey if it isn't running, stops it if it is (backend, floating bot, call window).
# MausBot is left running either way. Run once with -Install to point the Desktop's Spidey shortcut (which carries the chord) here.
param([switch]$Install)
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

if ($Install) {
  # The Desktop shortcut "Spidey" carries the chord: Windows runs this script whenever it's pressed, on or off.
  $sh = New-Object -ComObject WScript.Shell
  $lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "Spidey.lnk"
  $s = $sh.CreateShortcut($lnk)
  $s.TargetPath = "$env:WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe"
  $s.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$Root\toggle-spidey.ps1`""
  $s.WorkingDirectory = $Root
  $s.Hotkey = "Ctrl+Alt+Shift+J"
  $s.WindowStyle = 7                       # minimised: no window flashes up
  $s.Save()
  Write-Host "Ctrl+Alt+Shift+J (and the Spidey icon on the Desktop) now start and stop Spidey."
  return
}

$log = Join-Path $Root "data\toggle.log"
New-Item -ItemType Directory -Force (Join-Path $Root "data") | Out-Null
function Write-Log($line) { Add-Content -Path $log -Value "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $line" -Encoding utf8 }

# Spidey's own Python processes: the backend (also while it is still starting), the floating bot and its windows.
$venv = [regex]::Escape((Join-Path $Root ".venv"))
$mine = Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object {
  $_.ExecutablePath -match "^$venv" -and $_.CommandLine -match '-m\s+jarvis|bot_overlay|jarvis_(panel|board|island|memes|apps)' }
$backend = @($mine | Where-Object { $_.CommandLine -match '-m\s+jarvis' })
$listening = [bool](Get-NetTCPConnection -LocalPort 8600 -State Listen -ErrorAction SilentlyContinue)

if ($backend.Count -gt 0 -or $listening) {
  Write-Log "stop: backend $($backend.Count), other parts $(@($mine).Count - $backend.Count)"
  Get-NetTCPConnection -LocalPort 8600 -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
  $mine | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  # a live call's Brave window (its own profile, so no other Brave window is touched)
  Get-CimInstance Win32_Process -Filter "Name='brave.exe'" | Where-Object { $_.CommandLine -match 'brave-call' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  # MausBot's window back as it was if a call had it parked in the corner (the call itself is left running)
  if (Test-Path (Join-Path $env:TEMP "spidey-mausbot-window.json")) {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root "backend\jarvis\mausbot_call.ps1") -Action restore | Out-Null
  }
} else {
  Write-Log "start"
  & (Join-Path $Root "launch.ps1")
}
