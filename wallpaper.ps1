# Live Wallpaper engine: shows an HTML page as a borderless full-screen window kept behind every other window.
# Usage: powershell -ExecutionPolicy Bypass -File start-wallpaper.ps1 [-Wallpaper jarvis]
# Stop:  powershell -ExecutionPolicy Bypass -File stop-wallpaper.ps1
param()
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $edge) { throw "Microsoft Edge not found" }
$title = "Jarvis Orb"

Add-Type @"
using System; using System.Text; using System.Runtime.InteropServices;
public class LW {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc p, IntPtr l);
  [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern int SetWindowLong(IntPtr h, int i, int v);
  [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr h, int i);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int w, int hh, uint f);
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int i);
  public static IntPtr FindByTitle(string part) {
    IntPtr found = IntPtr.Zero;
    EnumWindows((h, l) => { var sb = new StringBuilder(256); GetWindowText(h, sb, 256); if (sb.ToString().Contains(part)) { found = h; return false; } return true; }, IntPtr.Zero);
    return found;
  }
}
"@
[void][LW]::SetProcessDPIAware()
Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" | Where-Object CommandLine -like "*jarvis-orb-edge*" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
$profile = Join-Path $env:TEMP "jarvis-orb-edge"
$sw = [LW]::GetSystemMetrics(0); $sh = [LW]::GetSystemMetrics(1)
$url = "http://127.0.0.1:47820/"
Start-Process $edge -ArgumentList "--kiosk","$url","--edge-kiosk-type=fullscreen", "--user-data-dir=`"$profile`"", "--no-first-run", "--window-position=0,0", "--window-size=$sw,$sh", "--disable-features=CalculateNativeWinOcclusion", "--disable-gpu-vsync", "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding", "--autoplay-policy=no-user-gesture-required" | Out-Null
$h = [IntPtr]::Zero
for ($i = 0; $i -lt 60 -and $h -eq [IntPtr]::Zero; $i++) { Start-Sleep -Milliseconds 250; $h = [LW]::FindByTitle($title) }
if ($h -eq [IntPtr]::Zero) { throw "Wallpaper window did not appear" }
# borderless (remove caption, frame, min/max), hidden from taskbar and Alt+Tab (tool window), never takes focus
$st = [LW]::GetWindowLong($h, -16); [void][LW]::SetWindowLong($h, -16, $st -band (-bnot 0x00CF0000))
$ex = [LW]::GetWindowLong($h, -20); [void][LW]::SetWindowLong($h, -20, ($ex -bor 0x80 -bor 0x08000000) -band (-bnot 0x40000))
$HWND_BOTTOM = [IntPtr]1
# Keep it at the back; this loop is what the stop script ends.
while ($true) { [void][LW]::SetWindowPos($h, $HWND_BOTTOM, 0, 0, $sw, $sh, 0x0010 -bor 0x0020 -bor 0x0004); Start-Sleep -Milliseconds 1500
  if (-not (Get-Process -Id ((Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" | Where-Object CommandLine -like "*jarvis-orb-edge*" | Select-Object -First 1).ProcessId) -ErrorAction SilentlyContinue)) { break } }

