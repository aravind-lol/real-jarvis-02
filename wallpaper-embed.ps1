Add-Type @"
using System; using System.Text; using System.Runtime.InteropServices;
public class WP {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern IntPtr FindWindow(string c, IntPtr t);[DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern IntPtr FindWindowEx(IntPtr p, IntPtr a, string c, IntPtr t);
  [DllImport("user32.dll")] public static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, IntPtr l, uint f, uint t, out IntPtr r);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc p, IntPtr l);
  [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern IntPtr SetParent(IntPtr c, IntPtr p);
  [DllImport("user32.dll")] public static extern int SetWindowLong(IntPtr h, int i, int v);
  [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr h, int i);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr a, int x, int y, int w, int hh, uint f);
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int i);
  public static IntPtr Find(string part) { IntPtr f = IntPtr.Zero;
    EnumWindows((h,l)=>{ var sb=new StringBuilder(256); GetWindowText(h,sb,256); if(sb.ToString().Contains(part)){f=h;return false;} return true;}, IntPtr.Zero); return f; }
}
"@
[void][WP]::SetProcessDPIAware()
$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe","$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") | ? { Test-Path $_ } | select -First 1
$w=[WP]::GetSystemMetrics(0); $h=[WP]::GetSystemMetrics(1)
Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" | ? CommandLine -like "*jarvis-orb-edge*" | % { Stop-Process -Id $_.ProcessId -Force -EA SilentlyContinue }
Start-Process $edge -ArgumentList "--kiosk","http://127.0.0.1:47820/","--user-data-dir=`"$env:TEMP\jarvis-orb-edge`"","--no-first-run","--edge-kiosk-type=fullscreen","--autoplay-policy=no-user-gesture-required","--use-fake-ui-for-media-stream","--disable-features=CalculateNativeWinOcclusion","--disable-backgrounding-occluded-windows","--disable-renderer-backgrounding" | Out-Null
$win=[IntPtr]::Zero; for($i=0;$i -lt 60 -and $win -eq [IntPtr]::Zero;$i++){ Start-Sleep -Milliseconds 250; $win=[WP]::Find("Jarvis Orb") }
if($win -eq [IntPtr]::Zero){ throw "no window" }
$pm=[WP]::FindWindow("Progman",[IntPtr]::Zero); $r=[IntPtr]::Zero
[void][WP]::SendMessageTimeout($pm,0x052C,[IntPtr]0xD,[IntPtr]1,0,1000,[ref]$r)
[void][WP]::SetParent($win,$pm)
$st=[WP]::GetWindowLong($win,-16); [void][WP]::SetWindowLong($win,-16,(($st -bor 0x40000000) -band (-bnot 0x80000000)))
$dv=[WP]::FindWindowEx($pm,[IntPtr]::Zero,"SHELLDLL_DefView",[IntPtr]::Zero)
[void][WP]::SetWindowPos($win,$dv,0,0,$w,$h,0x0050)
