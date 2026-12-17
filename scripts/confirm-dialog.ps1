# Arabic RTL confirmation dialog - FALLBACK/accessibility only.
# Default flow is voice-first: spoken question + spoken tamam/laa + pill.
# Direction B-glass visuals: beta3 el AI gold on frosted-glass navy card,
# no white title bar. Pure ASCII: Arabic arrives via env / base64 labels.
# Exit codes: 0 = yes, 2 = no / closed, 3 = timeout.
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

$title = $env:VA_CONFIRM_TITLE
$text = $env:VA_CONFIRM_TEXT
$timeout = 15
if ($env:VA_CONFIRM_TIMEOUT) { $timeout = [int]$env:VA_CONFIRM_TIMEOUT }
function From-B64 { param([string]$Value)
    return [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Value)) }
$yesText = From-B64 '2KrZhdin2YU='        # tamam
$noText = From-B64 '2KXZhNi62KfYoQ=='     # ilghaa

# DESIGN.md tokens: Ocean dark bg/surface, Warm amber, Warm ink.
$bg = [System.Drawing.Color]::FromArgb(11, 18, 32)
$ink = [System.Drawing.Color]::FromArgb(239, 224, 213)
$gold = [System.Drawing.Color]::FromArgb(242, 181, 68)
$line = [System.Drawing.Color]::FromArgb(61, 71, 86)

function Get-Font { param([float]$Size, [bool]$Bold)
    $style = [System.Drawing.FontStyle]::Regular
    if ($Bold) { $style = [System.Drawing.FontStyle]::Bold }
    foreach ($name in @('IBM Plex Sans Arabic', 'Segoe UI', 'Tahoma')) {
        try { return New-Object System.Drawing.Font($name, $Size, $style) } catch {}
    }
}
function Set-Rounded { param($Control, [int]$Radius)
    $p = New-Object System.Drawing.Drawing2D.GraphicsPath
    $w = $Control.Width; $h = $Control.Height; $d = $Radius * 2
    $p.AddArc(0, 0, $d, $d, 180, 90)
    $p.AddArc($w - $d, 0, $d, $d, 270, 90)
    $p.AddArc($w - $d, $h - $d, $d, $d, 0, 90)
    $p.AddArc(0, $h - $d, $d, $d, 90, 90)
    $p.CloseFigure()
    $Control.Region = New-Object System.Drawing.Region($p)
}

$form = New-Object System.Windows.Forms.Form
$form.Text = $title
$form.RightToLeft = [System.Windows.Forms.RightToLeft]::Yes
$form.RightToLeftLayout = $true
$form.TopMost = $true
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'None'
$form.ShowInTaskbar = $false
$form.Width = 560
$form.Height = 272
$form.BackColor = $bg
$formIcon = Join-Path (Split-Path $PSScriptRoot -Parent) 'assets\bta3-el-ai-icon.ico'
if (Test-Path $formIcon) {
    try { $form.Icon = New-Object System.Drawing.Icon($formIcon) } catch {}
}
Set-Rounded $form 24
$form.Add_Paint({
    $g = $_.Graphics
    $g.SmoothingMode = 'AntiAlias'
    # Glass sheen wash + thin light border under the gold line.
    $sheenRect = New-Object System.Drawing.Rectangle(0, 0, $form.Width, 130)
    $sheen = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        $sheenRect,
        [System.Drawing.Color]::FromArgb(40, 255, 255, 255),
        [System.Drawing.Color]::FromArgb(0, 255, 255, 255), 90.0)
    $g.FillRectangle($sheen, $sheenRect)
    $pen = New-Object System.Drawing.Pen($gold, 2)
    $bp = New-Object System.Drawing.Drawing2D.GraphicsPath
    $bw = $form.Width - 3; $bh = $form.Height - 3; $bd = 48
    $bp.AddArc(1, 1, $bd, $bd, 180, 90)
    $bp.AddArc($bw - $bd, 1, $bd, $bd, 270, 90)
    $bp.AddArc($bw - $bd, $bh - $bd, $bd, $bd, 0, 90)
    $bp.AddArc(1, $bh - $bd, $bd, $bd, 90, 90)
    $bp.CloseFigure()
    $_.Graphics.DrawPath($pen, $bp)
})

$textRight = 500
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
    $pic.SetBounds(472, 22, 62, 62)
    $form.Controls.Add($pic)
    $textRight = 458
}

$titleBox = New-Object System.Windows.Forms.Label
$titleBox.Text = $title
$titleBox.Font = Get-Font 17 $true
$titleBox.ForeColor = $ink
$titleBox.BackColor = [System.Drawing.Color]::Transparent
$titleBox.RightToLeft = [System.Windows.Forms.RightToLeft]::Yes
$titleBox.TextAlign = 'MiddleRight'
$titleBox.SetBounds(36, 22, ($textRight - 36), 48)
$form.Controls.Add($titleBox)

$label = New-Object System.Windows.Forms.Label
$label.Text = $text
$label.RightToLeft = [System.Windows.Forms.RightToLeft]::Yes
$label.TextAlign = 'TopRight'
$label.Font = Get-Font 14 $false
$label.ForeColor = $ink
$label.BackColor = [System.Drawing.Color]::Transparent
$label.SetBounds(36, 84, 488, 86)
$form.Controls.Add($label)

$script:result = 2
$yes = New-Object System.Windows.Forms.Button
$yes.Text = $yesText
$yes.Font = Get-Font 14 $true
$yes.SetBounds(292, 188, 196, 52)
$yes.BackColor = $gold
$yes.ForeColor = [System.Drawing.Color]::FromArgb(11, 18, 32)
$yes.FlatStyle = 'Flat'
$yes.FlatAppearance.BorderSize = 0
Set-Rounded $yes 26
$yes.Add_Click({ $script:result = 0; $form.Close() })
$form.Controls.Add($yes)

$no = New-Object System.Windows.Forms.Button
$no.Text = $noText
$no.Font = Get-Font 14 $false
$no.SetBounds(72, 188, 196, 52)
$no.BackColor = [System.Drawing.Color]::FromArgb(28, 38, 56)
$no.ForeColor = $ink
$no.FlatStyle = 'Flat'
$no.FlatAppearance.BorderColor = $gold
$no.FlatAppearance.BorderSize = 2
Set-Rounded $no 26
$no.Add_Click({ $script:result = 2; $form.Close() })
$form.Controls.Add($no)

# Timeout progress: thin gold bar shrinking along the bottom edge.
$script:elapsed = 0
$bar = New-Object System.Windows.Forms.Panel
$bar.BackColor = $gold
$bar.SetBounds(24, 256, 512, 4)
$form.Controls.Add($bar)
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 100
$timer.Add_Tick({
    $script:elapsed += 100
    $remain = 1.0 - ($script:elapsed / ($timeout * 1000.0))
    if ($remain -le 0) { $script:result = 3; $timer.Stop(); $form.Close() }
    else { $bar.Width = [int](512 * $remain) }
})
$timer.Start()

$form.Add_Shown({ Enable-Glass $form })
[void]$form.ShowDialog()
exit $script:result
