# Small voice-first status pill (direction B-glass: beta3 el AI, frosted glass).
# Pure ASCII: Arabic text arrives via environment variables from Python.
# Env: VA_PILL_LABEL, VA_PILL_SUB, VA_PILL_STATE, VA_PILL_SECONDS, VA_ICON
# Single-instance: close any older pill so states replace, never stack.
try {
    Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
        Where-Object { $_.ProcessId -ne $PID -and
            $_.CommandLine -like '*status-pill.ps1*' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
} catch {}
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

# --- B-glass: frosted glass (DWM acrylic blur-behind, graceful fallback) ---
if (-not ('VaGlass' -as [type])) {
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class VaGlass {
  [StructLayout(LayoutKind.Sequential)]
  public struct AccentPolicy { public int AccentState; public int AccentFlags;
    public int GradientColor; public int AnimationId; }
  [StructLayout(LayoutKind.Sequential)]
  public struct WinCompAttrData { public int Attribute; public IntPtr Data; public int Size; }
  [DllImport("user32.dll")] static extern int SetWindowCompositionAttribute(
    IntPtr hwnd, ref WinCompAttrData data);
  public static bool EnableAcrylic(IntPtr hwnd, int tintArgb) {
    try {
      var accent = new AccentPolicy { AccentState = 4, AccentFlags = 2,
        GradientColor = tintArgb, AnimationId = 0 };
      int size = Marshal.SizeOf(accent);
      IntPtr ptr = Marshal.AllocHGlobal(size);
      try {
        Marshal.StructureToPtr(accent, ptr, false);
        var data = new WinCompAttrData { Attribute = 19, Data = ptr, Size = size };
        return SetWindowCompositionAttribute(hwnd, ref data) != 0;
      } finally { Marshal.FreeHGlobal(ptr); }
    } catch { return false; }
  }
}
"@
}
function Enable-Glass { param($Form)
    # Translucent navy tint (ARGB 0xCC0B1220-ish) over acrylic blur.
    $ok = $false
    try { $ok = [VaGlass]::EnableAcrylic($Form.Handle, -870313461) } catch {}
    if (-not $ok) { $Form.Opacity = 0.92 } else { $Form.Opacity = 0.97 }
}

$label = $env:VA_PILL_LABEL
$sub = $env:VA_PILL_SUB
$state = $env:VA_PILL_STATE
$seconds = 4
if ($env:VA_PILL_SECONDS) { $seconds = [double]$env:VA_PILL_SECONDS }

# DESIGN.md tokens: Ocean dark surface, Warm amber accent, Teal accent.
$bg = [System.Drawing.Color]::FromArgb(11, 18, 32)
$ink = [System.Drawing.Color]::FromArgb(239, 224, 213)
$dim = [System.Drawing.Color]::FromArgb(216, 194, 176)
$accent = [System.Drawing.Color]::FromArgb(242, 181, 68)
if ($state -eq 'listening' -or $state -eq 'executing') {
    $accent = [System.Drawing.Color]::FromArgb(76, 218, 219)
}
if ($state -eq 'done') { $accent = [System.Drawing.Color]::FromArgb(109, 213, 140) }
if ($state -eq 'error') { $accent = [System.Drawing.Color]::FromArgb(242, 184, 181) }
if ($state -eq 'paused') { $accent = [System.Drawing.Color]::FromArgb(154, 165, 165) }

function Get-Font { param([float]$Size, [bool]$Bold)
    $style = [System.Drawing.FontStyle]::Regular
    if ($Bold) { $style = [System.Drawing.FontStyle]::Bold }
    foreach ($name in @('IBM Plex Sans Arabic', 'Segoe UI', 'Tahoma')) {
        try { return New-Object System.Drawing.Font($name, $Size, $style) } catch {}
    }
}

$form = New-Object System.Windows.Forms.Form
$form.FormBorderStyle = 'None'
$form.ShowInTaskbar = $false
$form.TopMost = $true
$form.RightToLeft = [System.Windows.Forms.RightToLeft]::Yes
$form.RightToLeftLayout = $true
$form.BackColor = $bg
$width = 420
$height = 64
$form.AutoScaleMode = 'None'
$form.ClientSize = New-Object System.Drawing.Size($width, $height)
$screen = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
$form.StartPosition = 'Manual'
$form.Location = New-Object System.Drawing.Point(
    ($screen.X + [int](($screen.Width - $width) / 2)),
    ($screen.Y + $screen.Height - $height - 28))
# Rounded pill region + accent outline drawn on paint.
$path = New-Object System.Drawing.Drawing2D.GraphicsPath
$r = $height
$path.AddArc(0, 0, $r, $r, 90, 180)
$path.AddArc($width - $r, 0, $r, $r, 270, 180)
$path.CloseFigure()
$form.Region = New-Object System.Drawing.Region($path)
$form.Add_Paint({
    $g = $_.Graphics
    $g.SmoothingMode = 'AntiAlias'
    # Glass sheen: soft white gradient wash across the top half.
    $sheenRect = New-Object System.Drawing.Rectangle(0, 0, $width, [int]($height / 2))
    $sheen = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        $sheenRect,
        [System.Drawing.Color]::FromArgb(46, 255, 255, 255),
        [System.Drawing.Color]::FromArgb(0, 255, 255, 255), 90.0)
    $g.FillPath($sheen, $path)
    # Thin light glass border, then a fine gold/accent inner line.
    $border = New-Object System.Drawing.Pen(
        [System.Drawing.Color]::FromArgb(120, 255, 255, 255), 1)
    $g.DrawPath($border, $path)
    $pen = New-Object System.Drawing.Pen(
        [System.Drawing.Color]::FromArgb(210, $accent.R, $accent.G, $accent.B), 2)
    $g.DrawPath($pen, $path)
})
$form.Add_Shown({ Enable-Glass $form })

$textRight = $width - 68
$iconPath = $env:VA_ICON
if (-not $iconPath) {
    $candidate = Join-Path (Split-Path $PSScriptRoot -Parent) 'assets\beta3-robot.png'
    if (Test-Path $candidate) { $iconPath = $candidate }
}
if ($iconPath -and (Test-Path $iconPath)) {
    $pic = New-Object System.Windows.Forms.PictureBox
    $pic.Image = [System.Drawing.Image]::FromFile($iconPath)
    $pic.SizeMode = 'Zoom'
    $pic.BackColor = [System.Drawing.Color]::Transparent
    $pic.SetBounds($width - 56, [int](($height - 44) / 2), 44, 44)
    $form.Controls.Add($pic)
} else {
    $textRight = $width - 40
}

$labelBox = New-Object System.Windows.Forms.Label
$labelBox.Text = $label
$labelBox.Font = Get-Font 14 $true
$labelBox.ForeColor = $ink
$labelBox.BackColor = [System.Drawing.Color]::Transparent
$labelBox.RightToLeft = [System.Windows.Forms.RightToLeft]::Yes
$labelBox.TextAlign = 'MiddleRight'
$labelBox.SetBounds(92, 4, ($textRight - 92), 30)
$form.Controls.Add($labelBox)

if ($sub) {
    $subBox = New-Object System.Windows.Forms.Label
    $subBox.Text = $sub
    $subBox.Font = Get-Font 10 $false
    $subBox.ForeColor = $dim
    $subBox.BackColor = [System.Drawing.Color]::Transparent
    $subBox.RightToLeft = [System.Windows.Forms.RightToLeft]::Yes
    $subBox.TextAlign = 'MiddleRight'
    $subBox.SetBounds(92, 34, ($textRight - 92), 26)
    $form.Controls.Add($subBox)
}

# Waveform bars, left side, accent coloured.
$form.Add_Paint({
    $brush = New-Object System.Drawing.SolidBrush($accent)
    $heights = @(8, 18, 28, 14, 22, 10, 18)
    for ($i = 0; $i -lt $heights.Count; $i++) {
        $bh = $heights[$i]
        $x = 26 + $i * 9
        $y = [int](($height - $bh) / 2)
        $_.Graphics.FillRectangle($brush, $x, $y, 5, $bh)
    }
})

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = [int]($seconds * 1000)
$timer.Add_Tick({ $timer.Stop(); $form.Close() })
$timer.Start()
[void]$form.ShowDialog()
exit 0
