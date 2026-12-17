# Voice-first status pill, direction B-glass (beta3 el AI, frosted glass).
# Pure ASCII: Arabic text arrives via environment variables from Python.
# Env: VA_PILL_LABEL, VA_PILL_SUB, VA_PILL_STATE, VA_PILL_SECONDS, VA_ICON
#
# Layout v3 (Ahmed: clean edges/border, not cluttered) - clear zones, RTL:
#   [waveform | answer text ......... | hairline | robot]
# Everything is custom-painted in ONE Paint handler (no child controls):
# WinForms PictureBox/Label fake transparency and paint boxy rectangles
# over acrylic; direct GDI+ drawing keeps the robot cutout truly
# transparent, the border a single anti-aliased line, and text unclipped.
# Answer state: panel anchored at the bottom, EXPANDS UPWARD with a
# smooth ease, auto-grows with wrapped text length (cap 8 lines, then
# older lines scroll up and fade). With VA_PILL_TYPEWRITER_SECONDS the
# words are written word-by-word in sync with the TTS playback duration
# (wake_service launches us at playback start with the exact duration).
# Compact state (no sub): 420x64.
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
    $ok = $false
    try { $ok = [VaGlass]::EnableAcrylic($Form.Handle, -870313461) } catch {}
    if (-not $ok) { $Form.Opacity = 0.96 } else { $Form.Opacity = 0.98 }
}

$script:label = $env:VA_PILL_LABEL
$script:sub = $env:VA_PILL_SUB
$script:state = $env:VA_PILL_STATE
$seconds = 4
if ($env:VA_PILL_SECONDS) { $seconds = [double]$env:VA_PILL_SECONDS }
$script:typeSeconds = 0
if ($env:VA_PILL_TYPEWRITER_SECONDS) {
    $script:typeSeconds = [double]$env:VA_PILL_TYPEWRITER_SECONDS
}

# DESIGN.md tokens: navy surface, warm amber accent, teal, calm green/red.
$script:ink = [System.Drawing.Color]::FromArgb(245, 238, 228)
$script:dim = [System.Drawing.Color]::FromArgb(222, 208, 192)
$script:gold = [System.Drawing.Color]::FromArgb(242, 181, 68)
$script:accent = $script:gold
if ($script:state -in @('listening','executing','thinking','answering',
    'searching','browsing','opening','confirming')) {
    $script:accent = [System.Drawing.Color]::FromArgb(76, 218, 219)
}
if ($script:state -eq 'done') {
    $script:accent = [System.Drawing.Color]::FromArgb(109, 213, 140)
}
if ($script:state -eq 'error') {
    $script:accent = [System.Drawing.Color]::FromArgb(242, 184, 181)
}
if ($script:state -eq 'paused') {
    $script:accent = [System.Drawing.Color]::FromArgb(154, 165, 165)
}
# State label stays small gold (error/paused follow their accent).
$script:labelColor = $script:gold
if ($script:state -eq 'error' -or $script:state -eq 'paused') {
    $script:labelColor = $script:accent
}

function Get-Font { param([float]$Size, [bool]$Bold)
    $style = [System.Drawing.FontStyle]::Regular
    if ($Bold) { $style = [System.Drawing.FontStyle]::Bold }
    foreach ($name in @('IBM Plex Sans Arabic', 'Segoe UI', 'Tahoma')) {
        try {
            $f = New-Object System.Drawing.Font($name, $Size, $style)
            if ($f.Name -eq $name) { return $f }
        } catch {}
    }
    return New-Object System.Drawing.Font('Tahoma', $Size, $style)
}

# --- Geometry: generous zones, nothing touches anything else. ---
$script:hasSub = -not [string]::IsNullOrWhiteSpace($script:sub)
if ($script:hasSub) { $script:W = 560 } else { $script:W = 420 }
$script:H = 64
$script:radius = 30
$script:robotSize = 56
if (-not $script:hasSub) { $script:robotSize = 46 }
# Robot zone: rightmost 76px. Hairline divider, then text zone.
$script:robotX = $script:W - 16 - $script:robotSize
$script:dividerX = $script:W - 88
# Safe padding: text never touches divider or panel edge.
$script:textRight = $script:dividerX - 24
if ($script:hasSub) { $script:textLeft = 36 } else { $script:textLeft = 92 }

$iconPath = $env:VA_ICON
if (-not $iconPath) {
    $candidate = Join-Path (Split-Path $PSScriptRoot -Parent) 'assets\beta3-robot.png'
    if (Test-Path $candidate) { $iconPath = $candidate }
}
$script:robot = $null
if ($iconPath -and (Test-Path $iconPath)) {
    try { $script:robot = [System.Drawing.Image]::FromFile($iconPath) } catch {}
}
if (-not $script:robot) { $script:textRight = $script:W - 28 }

# --- Wrap answer text into lines; panel height follows line count. ---
$script:labelFont = Get-Font 11 $true
$script:subFont = Get-Font 12 $false
$script:compactFont = Get-Font 15 $true
$script:lines = @()
$script:totalWords = 0
$script:lineHeight = 23
$script:maxLines = 8
if ($script:hasSub) {
    $bmp = New-Object System.Drawing.Bitmap(1, 1)
    $mg = [System.Drawing.Graphics]::FromImage($bmp)
    $mfmt = New-Object System.Drawing.StringFormat
    $mfmt.FormatFlags = [System.Drawing.StringFormatFlags]::DirectionRightToLeft
    # Wrap 16px inside the safe area: GDI measure/draw can differ
    # by a few px with RTL shaping; first/last words must not clip.
    $maxW = $script:textRight - $script:textLeft - 16
    foreach ($para in ($script:sub -split "`n")) {
        $cur = ''
        foreach ($word in ($para -split ' ' | Where-Object { $_ })) {
            $trial = if ($cur) { "$cur $word" } else { $word }
            $trialWidth = $mg.MeasureString($trial, $script:subFont, 10000, $mfmt).Width
            if ($trialWidth -le $maxW -or -not $cur) { $cur = $trial }
            else {
                $script:lines += $cur
                $script:totalWords += ($cur -split ' ').Count
                $cur = $word
            }
        }
        if ($cur) {
            $script:lines += $cur
            $script:totalWords += ($cur -split ' ').Count
        }
    }
    $mg.Dispose(); $bmp.Dispose(); $mfmt.Dispose()
    $visible = [Math]::Min($script:lines.Count, $script:maxLines)
    $script:targetH = 38 + $visible * $script:lineHeight + 14
} else {
    $script:targetH = 64
}
$script:revealed = $script:totalWords
if ($script:typeSeconds -gt 0) { $script:revealed = 0 }
$script:startedAt = [DateTime]::UtcNow

function New-RoundedPath {
    param([float]$X, [float]$Y, [float]$W, [float]$H, [float]$R)
    $p = New-Object System.Drawing.Drawing2D.GraphicsPath
    $d = $R * 2
    $p.AddArc($X, $Y, $d, $d, 180, 90)
    $p.AddArc($X + $W - $d, $Y, $d, $d, 270, 90)
    $p.AddArc($X + $W - $d, $Y + $H - $d, $d, $d, 0, 90)
    $p.AddArc($X, $Y + $H - $d, $d, $d, 90, 90)
    $p.CloseFigure()
    return $p
}

$form = New-Object System.Windows.Forms.Form
$form.FormBorderStyle = 'None'
$form.ShowInTaskbar = $false
$form.TopMost = $true
$form.AutoScaleMode = 'None'
$form.DoubleBuffered = $true
$form.BackColor = [System.Drawing.Color]::FromArgb(11, 18, 32)
$form.ClientSize = New-Object System.Drawing.Size($script:W, $script:H)
$screen = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
$form.StartPosition = 'Manual'
# Bottom-anchored: expansion grows UPWARD, bottom edge never moves.
$script:bottomY = $screen.Y + $screen.Height - 28
$script:leftX = $screen.X + [int](($screen.Width - $script:W) / 2)
$form.Location = New-Object System.Drawing.Point(
    $script:leftX, ($script:bottomY - $script:H))
# Region inset by 1px so the painted border is never clipped by the edge.
$regionPath = New-RoundedPath 0 0 $script:W $script:H $script:radius
$form.Region = New-Object System.Drawing.Region($regionPath)

$form.Add_Paint({
    $g = $_.Graphics
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
    $g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
    $W = $script:W; $H = $form.ClientSize.Height

    # Glass body: one smooth vertical navy gradient, clipped to the pill.
    $body = New-RoundedPath 0.75 0.75 ($W - 1.5) ($H - 1.5) ($script:radius - 0.75)
    $g.SetClip($body)
    $gradRect = New-Object System.Drawing.RectangleF(0, 0, $W, $H)
    $grad = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        $gradRect,
        [System.Drawing.Color]::FromArgb(238, 24, 36, 58),
        [System.Drawing.Color]::FromArgb(238, 10, 16, 30), 90.0)
    $g.FillRectangle($grad, 0, 0, $W, $H)
    # Soft top sheen, fading out by mid-height (no hard band).
    $sheenRect = New-Object System.Drawing.RectangleF(0, 0, $W, ($H * 0.55))
    $sheen = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        $sheenRect,
        [System.Drawing.Color]::FromArgb(34, 255, 255, 255),
        [System.Drawing.Color]::FromArgb(0, 255, 255, 255), 90.0)
    $g.FillRectangle($sheen, $sheenRect)

    # Hairline divider between text and robot zones.
    if ($script:robot) {
        $divPen = New-Object System.Drawing.Pen(
            [System.Drawing.Color]::FromArgb(46, 255, 255, 255), 1)
        $g.DrawLine($divPen, $script:dividerX, 18, $script:dividerX, ($H - 18))
        $divPen.Dispose()
    }

    # Robot: transparent cutout drawn directly (no PictureBox box).
    if ($script:robot) {
        $ry = [int](($H - $script:robotSize) / 2)
        $g.DrawImage($script:robot, $script:robotX, $ry,
                     $script:robotSize, $script:robotSize)
    }

    # Waveform bars only in compact (listening-style) states, far left,
    # clear of the text zone. Answer state stays calm: no bars.
    if (-not $script:hasSub) {
        $brush = New-Object System.Drawing.SolidBrush($script:accent)
        $heights = @(8, 18, 28, 14, 22, 10)
        for ($i = 0; $i -lt $heights.Count; $i++) {
            $bh = $heights[$i]
            $x = 28 + $i * 9
            $y = [int](($H - $bh) / 2)
            $bar = New-RoundedPath $x $y 5 $bh 2.5
            $g.FillPath($brush, $bar)
            $bar.Dispose()
        }
        $brush.Dispose()
    }

    # Text zone: label (small gold) over answer lines. Typewriter:
    # only revealed words are drawn; long text scrolls (last 8 lines,
    # oldest visible line faded). Nothing touches the border.
    $fmt = New-Object System.Drawing.StringFormat
    $fmt.FormatFlags = [System.Drawing.StringFormatFlags]::DirectionRightToLeft
    $fmt.Alignment = [System.Drawing.StringAlignment]::Near
    $fmt.Trimming = [System.Drawing.StringTrimming]::EllipsisCharacter
    $textW = $script:textRight - $script:textLeft
    if ($script:hasSub) {
        $labelBrush = New-Object System.Drawing.SolidBrush($script:labelColor)
        $labelRect = New-Object System.Drawing.RectangleF(
            $script:textLeft, 12, $textW, 22)
        $g.DrawString($script:label, $script:labelFont, $labelBrush,
                      $labelRect, $fmt)
        $labelBrush.Dispose()
        # Which lines are (partly) revealed?
        $remaining = $script:revealed
        $drawLines = @()
        foreach ($line in $script:lines) {
            if ($remaining -le 0) { break }
            $words = $line -split ' '
            $take = [Math]::Min($remaining, $words.Count)
            $drawLines += ($words[0..($take - 1)] -join ' ')
            $remaining -= $take
        }
        $scrolled = $drawLines.Count -gt $script:maxLines
        if ($scrolled) {
            $drawLines = $drawLines[($drawLines.Count - $script:maxLines)..($drawLines.Count - 1)]
        }
        for ($i = 0; $i -lt $drawLines.Count; $i++) {
            $alpha = 255
            if ($scrolled -and $i -eq 0) { $alpha = 110 }
            $brush = New-Object System.Drawing.SolidBrush(
                [System.Drawing.Color]::FromArgb($alpha, $script:ink.R,
                    $script:ink.G, $script:ink.B))
            $rect = New-Object System.Drawing.RectangleF(
                $script:textLeft, (38 + $i * $script:lineHeight), $textW,
                $script:lineHeight)
            $g.DrawString($drawLines[$i], $script:subFont, $brush, $rect, $fmt)
            $brush.Dispose()
        }
        # Gold caret after the last revealed word while still writing.
        if ($script:typeSeconds -gt 0 -and
            $script:revealed -lt $script:totalWords -and
            $drawLines.Count -gt 0) {
            $last = $drawLines[$drawLines.Count - 1]
            $lw = $g.MeasureString($last, $script:subFont, 10000, $fmt).Width
            $cx = $script:textRight - $lw - 8
            $cy = 38 + ($drawLines.Count - 1) * $script:lineHeight + 3
            $caretBrush = New-Object System.Drawing.SolidBrush($script:gold)
            $caret = New-RoundedPath $cx $cy 3 16 1.5
            $g.FillPath($caretBrush, $caret)
            $caret.Dispose(); $caretBrush.Dispose()
        }
    } else {
        $labelBrush = New-Object System.Drawing.SolidBrush($script:ink)
        $fmt.LineAlignment = [System.Drawing.StringAlignment]::Center
        $labelRect = New-Object System.Drawing.RectangleF(
            $script:textLeft, 6, $textW, ($H - 12))
        $g.DrawString($script:label, $script:compactFont, $labelBrush,
                      $labelRect, $fmt)
        $labelBrush.Dispose()
    }
    $fmt.Dispose()
    $g.ResetClip()

    # Single clean border: one 1.2px anti-aliased line, inset so it is
    # fully inside the region (no double edge, no clipped rough rim).
    $borderPath = New-RoundedPath 0.75 0.75 ($W - 1.5) ($H - 1.5) ($script:radius - 0.75)
    $borderPen = New-Object System.Drawing.Pen(
        [System.Drawing.Color]::FromArgb(150, 255, 226, 170), 1.2)
    $g.DrawPath($borderPen, $borderPath)
    $borderPen.Dispose(); $borderPath.Dispose()
    $grad.Dispose(); $sheen.Dispose(); $body.Dispose()
})
$form.Add_Shown({ Enable-Glass $form })

$script:lifeSeconds = $seconds
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 33
$timer.Add_Tick({
    $elapsed = ([DateTime]::UtcNow - $script:startedAt).TotalSeconds
    if ($elapsed -ge $script:lifeSeconds) {
        $timer.Stop(); $form.Close(); return
    }
    $dirty = $false
    # Smooth upward expansion (ease-out, ~300ms), bottom anchored.
    $curH = $form.ClientSize.Height
    if ($curH -ne $script:targetH) {
        $t = [Math]::Min(1.0, $elapsed / 0.30)
        $ease = 1 - [Math]::Pow(1 - $t, 3)
        $newH = [int][Math]::Round(64 + ($script:targetH - 64) * $ease)
        if ($t -ge 1.0) { $newH = $script:targetH }
        if ($newH -ne $curH) {
            $form.ClientSize = New-Object System.Drawing.Size($script:W, $newH)
            $form.Location = New-Object System.Drawing.Point(
                $script:leftX, ($script:bottomY - $newH))
            $rp = New-RoundedPath 0 0 $script:W $newH $script:radius
            $oldRegion = $form.Region
            $form.Region = New-Object System.Drawing.Region($rp)
            if ($oldRegion) { $oldRegion.Dispose() }
            $rp.Dispose()
            $dirty = $true
        }
    }
    # Typewriter reveal synced to TTS duration.
    if ($script:typeSeconds -gt 0 -and
        $script:revealed -lt $script:totalWords) {
        $progress = [Math]::Min(1.0, $elapsed / $script:typeSeconds)
        $want = [int][Math]::Floor($progress * $script:totalWords)
        if ($elapsed -ge $script:typeSeconds) { $want = $script:totalWords }
        if ($want -ne $script:revealed) {
            $script:revealed = $want
            $dirty = $true
        }
    }
    if ($dirty) { $form.Invalidate() }
})
$timer.Start()
[void]$form.ShowDialog()
if ($script:robot) { $script:robot.Dispose() }
exit 0
