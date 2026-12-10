# Starts, ends, mutes or reports MausBot's own Live call by pressing its buttons through Windows UI Automation (the
# same accessibility interface screen readers use). Nothing is typed and no other window is touched.
#   -Action state      -> {"running":bool,"on_call":bool,"muted":bool,"call_button":"Live call with Jarvis"|null}
#   -Action start      -> presses "Live call with <Bot>" (the bot named -Bot if there are several)
#   -Action end        -> presses "Hang up"
#   -Action mute / unmute / mutetoggle -> presses the call's "Mute" / "Unmute" button
#   -Action restore    -> puts MausBot's window back as it was before the call (Spidey stopping)
#   -Action serve      -> stays running: reads one action per line on stdin, answers one JSON line each (fast: no
#                         PowerShell start-up per key press). Spidey keeps one of these open.
# Prints one line of JSON per action.
param([ValidateSet("state", "start", "end", "mute", "unmute", "mutetoggle", "restore", "serve")][string]$Action = "state",
      [string]$Bot = "Jarvis")
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$AE = [System.Windows.Automation.AutomationElement]
$TS = [System.Windows.Automation.TreeScope]
$CT = [System.Windows.Automation.ControlType]
Add-Type @'
using System; using System.Text; using System.Collections.Generic; using System.Runtime.InteropServices;
public class MW {
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
  [StructLayout(LayoutKind.Sequential)] public struct WP { public int len, flags, show; public POINT min, max; public RECT normal; }
  delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr l);
  [DllImport("user32.dll")] static extern int GetWindowThreadProcessId(IntPtr h, out int pid);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
  [DllImport("user32.dll")] public static extern bool GetWindowPlacement(IntPtr h, ref WP p);
  [DllImport("user32.dll")] public static extern bool SetWindowPlacement(IntPtr h, ref WP p);
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int i);
  // MausBot's real window: the titled Chromium window of its processes with the biggest normal size, visible or not
  // (Process.MainWindowHandle can point at a tooltip, and a window hidden in the tray has none at all).
  public static IntPtr FindMain(int[] pids) {
    IntPtr best = IntPtr.Zero; long area = 0;
    var set = new HashSet<int>(pids);
    EnumWindows((h, l) => {
      int pid; GetWindowThreadProcessId(h, out pid);
      if (!set.Contains(pid)) return true;
      var t = new StringBuilder(256); GetWindowText(h, t, 256);
      var c = new StringBuilder(256); GetClassName(h, c, 256);
      if (t.Length == 0 || c.ToString() != "Chrome_WidgetWin_1") return true;
      var p = new WP(); p.len = Marshal.SizeOf(typeof(WP)); GetWindowPlacement(h, ref p);
      long a = (long)(p.normal.R - p.normal.L) * (p.normal.B - p.normal.T);
      if (a > area) { area = a; best = h; }
      return true;
    }, IntPtr.Zero);
    return best;
  }
  public static WP Placement(IntPtr h) { var p = new WP(); p.len = Marshal.SizeOf(typeof(WP)); GetWindowPlacement(h, ref p); return p; }
  [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint f);
  [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
  const uint NOACTIVATE = 0x10;
  public static RECT Rect(IntPtr h) { RECT r; GetWindowRect(h, out r); return r; }
  // The call's corner: shown without focus at (x, y, w x ht), kept above other windows so it never stops updating.
  // MausBot won't shrink below about 1068 x 784, so most of it is pushed past the bottom-left edge: only a strip
  // (visW x visH) shows. Partly on screen still counts as shown, so it keeps updating.
  public static void ToCorner(IntPtr h, int left, int bottom, int visW, int visH) {
    if (IsIconic(h) || !IsWindowVisible(h)) ShowWindow(h, 4);          // SW_SHOWNOACTIVATE
    // Shrink it first (it stops at its own minimum): a screen-sized animated window kept on top is a lot of work for
    // the graphics driver, and a black-screen driver reset happened during a call with it at full size.
    SetWindowPos(h, new IntPtr(-1), 0, 0, 900, 640, NOACTIVATE | 0x2);  // TOPMOST, NOMOVE
    RECT r = Rect(h);
    SetWindowPos(h, new IntPtr(-1), left - (r.R - r.L - visW), bottom - visH, 0, 0, NOACTIVATE | 0x1);  // TOPMOST, NOSIZE
  }
  // Back exactly where and how it was (its saved placement, in the same coordinates it was read in), no longer on top.
  // show: 7 minimised, 0 hidden, 4 shown, 3 maximised.
  public static void PutBack(IntPtr h, int l, int t, int r, int b, int show) {
    SetWindowPos(h, new IntPtr(-2), 0, 0, 0, 0, NOACTIVATE | 0x1 | 0x2);  // HWND_NOTOPMOST, keep size and place
    var p = Placement(h); p.flags = 0; p.show = show;
    p.normal.L = l; p.normal.T = t; p.normal.R = r; p.normal.B = b;
    SetWindowPlacement(h, ref p);
  }
}
'@
$ParkFile = Join-Path $env:TEMP "spidey-mausbot-window.json"
$cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $CT::Button)

function Get-Hwnd {
  $ids = [int[]]@(Get-Process Jarvis, OpenMausBot -ErrorAction SilentlyContinue | ForEach-Object Id)
  if (-not $ids.Count) { return [IntPtr]::Zero }
  return [MW]::FindMain($ids)
}
Add-Type -AssemblyName System.Windows.Forms
$CornerW = 360; $CornerH = 260          # the strip of MausBot left showing, bottom-left (Spidey lives bottom-right)
# During a call MausBot's window sits small in the bottom-left corner, above other windows and without taking focus:
# a minimised, hidden or covered window stops updating what UI Automation sees (the call's state and its captions).
# Put back exactly as it was when the call ends.
$Saved = $null                          # the window's placement before the call (also in $ParkFile, for a restart)
function Set-Parked($h) {
  if ((Test-Path $ParkFile) -and [MW]::IsWindowVisible($h) -and -not [MW]::IsIconic($h)) { return }   # already in the corner
  if (-not (Test-Path $ParkFile)) {
    $p = [MW]::Placement($h)
    $show = $(if ($script:Opened -or -not [MW]::IsWindowVisible($h)) { 0 } elseif ([MW]::IsIconic($h)) { 7 } elseif ($p.show -eq 3) { 3 } else { 4 })
    @{ show = $show; l = $p.normal.L; t = $p.normal.T; r = $p.normal.R; b = $p.normal.B } |
      ConvertTo-Json -Compress | Set-Content $ParkFile
  }
  $wa = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
  $was = [MW]::IsIconic($h) -or -not [MW]::IsWindowVisible($h)
  [MW]::ToCorner($h, $wa.Left, $wa.Bottom, $CornerW, $CornerH)
  if ($was) { Start-Sleep -Milliseconds 150 }               # a window just shown needs a moment to fill in
}
function Restore-Parked($h) {
  try { $o = Get-Content $ParkFile -Raw -ErrorAction Stop | ConvertFrom-Json } catch { return }   # no file / already put back
  Remove-Item $ParkFile -ErrorAction SilentlyContinue
  [MW]::PutBack($h, [int]$o.l, [int]$o.t, [int]$o.r, [int]$o.b, [int]$o.show)
}

function New-NameCond([string[]]$names) {
  $c = @(foreach ($n in $names) { New-Object System.Windows.Automation.PropertyCondition($AE::NameProperty, $n) })
  $byName = if ($c.Count -eq 1) { $c[0] } else { New-Object System.Windows.Automation.OrCondition($c) }
  return New-Object System.Windows.Automation.AndCondition($cond, $byName)
}
$CallNames = New-NameCond @("Hang up", "Mute", "Unmute", "Live call with $Bot")
$HangCond = New-NameCond @("Hang up")
function Get-Buttons($root) { $root.FindAll($TS::Descendants, $CallNames) }
function Find-Button($root, [string]$pattern) {
  if ($pattern -eq '^Hang up$') { return $root.FindFirst($TS::Descendants, $HangCond) }
  foreach ($b in (Get-Buttons $root)) { if ($b.Current.Name -match $pattern) { return $b } }
  return $null
}
function Get-State($root) {
  $s = @{ call = $null; hang = $null; mute = $null; unmute = $null }
  foreach ($b in (Get-Buttons $root)) {
    $n = $b.Current.Name
    if (-not $s.hang -and $n -match '^Hang up$') { $s.hang = $b }
    elseif (-not $s.mute -and $n -match '^Mute$') { $s.mute = $b }
    elseif (-not $s.unmute -and $n -match '^Unmute$') { $s.unmute = $b }
    elseif ($n -match '^Live call with (.+)$') { if (-not $s.call -or $Matches[1] -eq $Bot) { $s.call = $b } }
  }
  return $s
}
function Invoke-Button($b) {          # a plain button (Invoke) or an on/off one such as Mute (Toggle)
  $pat = $null
  if ($b.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) { $pat.Invoke(); return }
  if ($b.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pat)) { $pat.Toggle(); return }
  throw "the '$($b.Current.Name)' button can't be pressed"
}

# Any action that leaves no call on puts MausBot's window back (a failed start, a mute with no call, an end).
function Invoke-Action([string]$act) {
  if ($act -eq "restore") {
    $h = Get-Hwnd
    if ($h -ne [IntPtr]::Zero) { Restore-Parked $h }
    return @{ running = ($h -ne [IntPtr]::Zero); restored = $true }
  }
  $out = Invoke-CallAction $act
  if (-not $out.on_call -and (Test-Path $ParkFile)) {
    $h = Get-Hwnd
    if ($h -ne [IntPtr]::Zero) { Restore-Parked $h }
  }
  return $out
}

$Opened = $false                        # the window didn't exist (MausBot started hidden) and was opened for the call
function Open-Window {
  # MausBot started with --omb-hidden has no window at all. Launching the app again only makes the running copy show
  # its window (single-instance lock), never a second copy.
  $exe = (Get-Process Jarvis, OpenMausBot -ErrorAction SilentlyContinue | Select-Object -First 1).Path
  if (-not $exe) { return [IntPtr]::Zero }
  Start-Process $exe | Out-Null
  for ($i = 0; $i -lt 100; $i++) {      # up to 10 s, polled every 0.1 s
    $h = Get-Hwnd
    if ($h -ne [IntPtr]::Zero) { return $h }
    Start-Sleep -Milliseconds 100
  }
  return [IntPtr]::Zero
}
function Invoke-CallAction([string]$act) {
  $script:Opened = $false
  $h = Get-Hwnd
  if ($h -eq [IntPtr]::Zero -and $act -in @("start", "mute", "unmute", "mutetoggle")) {
    $h = Open-Window
    if ($h -ne [IntPtr]::Zero) { $script:Opened = $true }
  }
  if ($h -eq [IntPtr]::Zero) {
    return @{ running = [bool](Get-Process Jarvis, OpenMausBot -ErrorAction SilentlyContinue); on_call = $false;
              muted = $false; call_button = $null; error = "MausBot isn't running" }
  }
  # A minimised or tray-hidden window stops updating what UI Automation sees (a started call looked like none), so
  # for anything but a plain state check during a call it is parked off-screen first (shown, but out of sight).
  if ($act -ne "state" -or (Test-Path $ParkFile)) { Set-Parked $h }
  $root = $AE::FromHandle($h)
  $s = Get-State $root
  $state = @{ running = $true; on_call = [bool]$s.hang; muted = [bool]$s.unmute
              call_button = $(if ($s.call) { $s.call.Current.Name } else { $null }) }
  switch ($act) {
    "state" { if (-not $s.hang) { Restore-Parked $h }; return $state }   # call over (maybe ended in MausBot): window back
    "start" {
      if ($s.hang) { $state.note = "already on a call"; return $state }
      if (-not $s.call) {
        # MausBot opened on another page (a fresh start shows the inbox): open the bot's chat from the sidebar. Its row
        # is named "<Bot> · <role> ...", while the message previews under it are named "<Bot>: <text>".
        $row = $null
        foreach ($b in $root.FindAll($TS::Descendants, $cond)) {
          if ($b.Current.Name -match ('^' + [regex]::Escape($Bot) + '\s[^:]')) { $row = $b; break }
        }
        if ($row) {
          Invoke-Button $row
          for ($i = 0; $i -lt 40 -and -not $s.call; $i++) {      # up to 4 s for the chat to load
            Start-Sleep -Milliseconds 100
            $s = Get-State $root
          }
        }
      }
      if (-not $s.call) { $state.error = "no 'Live call with $Bot' button: open the $Bot chat in MausBot"; return $state }
      Invoke-Button $s.call
      for ($i = 0; $i -lt 200; $i++) {       # up to 20 s for the call to come up
        Start-Sleep -Milliseconds 100
        if (Find-Button $root '^Hang up$') { return @{ running = $true; on_call = $true; muted = $false } }
      }
      return @{ running = $true; on_call = $false; muted = $false; error = "pressed the call button but no call came up within 20 s" }
    }
    "end" {
      if (-not $s.hang) { Restore-Parked $h; $state.note = "no call to end"; return $state }
      Invoke-Button $s.hang
      for ($i = 0; $i -lt 100; $i++) {
        Start-Sleep -Milliseconds 100
        if (-not (Find-Button $root '^Hang up$')) { Restore-Parked $h; return @{ running = $true; on_call = $false; muted = $false } }
      }
      return @{ running = $true; on_call = $true; muted = $state.muted; error = "pressed Hang up but the call is still on" }
    }
    default {                                 # mute / unmute / mutetoggle
      if (-not $s.hang) { $state.note = "no call"; return $state }
      $want = switch ($act) { "mute" { $true } "unmute" { $false } default { -not $state.muted } }
      $btn = if ($want) { $s.mute } else { $s.unmute }
      if ($want -eq $state.muted) { return $state }
      if (-not $btn) { $state.error = "MausBot's $(if ($want) { 'Mute' } else { 'Unmute' }) button wasn't found"; return $state }
      Invoke-Button $btn
      $state.muted = $want
      return $state
    }
  }
}

if ($Action -eq "serve") {
  while ($null -ne ($line = [Console]::In.ReadLine())) {
    $act = $line.Trim()
    if (-not $act) { continue }
    try { $out = if ($act -in "state", "start", "end", "mute", "unmute", "mutetoggle", "restore") { Invoke-Action $act } else { @{ error = "unknown action" } } }
    catch { $out = @{ on_call = $false; error = "$($_.Exception.Message)" } }
    [Console]::Out.WriteLine(($out | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
  }
  exit 0
}
try { Invoke-Action $Action | ConvertTo-Json -Compress } catch { @{ on_call = $false; error = "$($_.Exception.Message)" } | ConvertTo-Json -Compress }
