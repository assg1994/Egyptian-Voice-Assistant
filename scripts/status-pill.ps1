# Voice-first status pill + message bubble, direction B-glass.
# Pure ASCII: Arabic text arrives via environment variables from Python.
# Env: VA_PILL_LABEL, VA_PILL_SUB, VA_PILL_STATE, VA_PILL_SECONDS,
#      VA_PILL_TYPEWRITER_SECONDS, VA_ICON
#
# Layout v5 (Ahmed: glass list rises ABOVE the pill, like a message):
#   [ glass message bubble - grows upward with the text ]
#                      v  (subtle tail)
#   [ base pill 560x64: waveform | state label | robot ]
# The base pill stays fixed at the bottom and always shows the live
# state (listening/answering/searching/...). The spoken text lives in
# a SEPARATE glass message card above it, with a small gap and a
# subtle tail pointing down toward the pill. The card is bottom-
# anchored and grows UPWARD as more lines are revealed; words are
# written word-by-word in sync with TTS playback duration.
# Everything custom-painted (no child controls): WinForms child controls
# Label fake transparency and paint boxy rectangles over acrylic;
# direct GDI+ keeps the robot cutout transparent and borders clean.
# Clean bubble-card popup (soft shadow, rounded, minimal) v8.
# Anti-flicker v6/v7: ONE persistent process. Bubble is PRE-SIZED to
# the final text height before reveal (geometry never changes during
# typewriter); pill/bubble backgrounds are rendered ONCE to cached
# bitmaps and blitted - edges never redraw, so no shimmer/jitter. pill.py writes updates to a
# JSON state file (VA_PILL_STATE_FILE); this script polls it and updates
# label/text in place - windows are never recreated per word or state.
# Bubble form size is FIXED; the card grows inside it (repaint only, no
# window resize/move), region updates are throttled, and invalidation is
# partial (waveform rect / text rect only). Double-buffered throughout.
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
$script:stateFile = $env:VA_PILL_STATE_FILE
$script:stateStamp = $null
$script:typeSeconds = 0
if ($env:VA_PILL_TYPEWRITER_SECONDS) {
    $script:typeSeconds = [double]$env:VA_PILL_TYPEWRITER_SECONDS
}

# DESIGN.md tokens: navy surface, warm amber accent, teal, calm green/red.
$script:ink = [System.Drawing.Color]::FromArgb(245, 238, 228)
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
$script:labelColor = $script:gold
if ($script:state -eq 'error' -or $script:state -eq 'paused') {
    $script:labelColor = $script:accent
}
function Update-Accent {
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
    $script:labelColor = $script:gold
    if ($script:state -eq 'error' -or $script:state -eq 'paused') {
        $script:labelColor = $script:accent
    }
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

function New-RoundedPath {
    param([float]$X, [float]$Y, [float]$Wid, [float]$Hei, [float]$Rad)
    $p = New-Object System.Drawing.Drawing2D.GraphicsPath
    $d = $Rad * 2
    $p.AddArc($X, $Y, $d, $d, 180, 90)
    $p.AddArc($X + $Wid - $d, $Y, $d, $d, 270, 90)
    $p.AddArc($X + $Wid - $d, $Y + $Hei - $d, $d, $d, 0, 90)
    $p.AddArc($X, $Y + $Hei - $d, $d, $d, 90, 90)
    $p.CloseFigure()
    return $p
}

# --- Geometry: fixed base pill; message bubble floats above it. ---
$script:pillW = 560
$script:pillH = 64
$script:pillRadius = 30
$script:shadowPad = 14
$script:robotSize = 48
$script:robotX = $script:pillW - 14 - $script:robotSize
$script:dividerX = $script:pillW - 82
$script:labelRight = $script:dividerX - 22
$script:labelLeft = 96

$script:hasSub = -not [string]::IsNullOrWhiteSpace($script:sub)
$script:bubbleW = 560
$script:bubbleRadius = 24
$script:gapY = 12
$script:tailH = 10
$script:tailCx = $script:bubbleW - 52
$script:padX = 28
$script:padTop = 17
$script:padBottom = 15
$script:lineHeight = 24
$script:maxLines = 8

$iconPath = $env:VA_ICON
if (-not $iconPath) {
    $candidate = Join-Path (Split-Path $PSScriptRoot -Parent) 'assets\beta3-robot.png'
    if (Test-Path $candidate) { $iconPath = $candidate }
}
$script:robot = $null
if ($iconPath -and (Test-Path $iconPath)) {
    try { $script:robot = [System.Drawing.Image]::FromFile($iconPath) } catch {}
}
if (-not $script:robot) { $script:labelRight = $script:pillW - 28 }

$script:labelFont = Get-Font 15 $true
$script:subFont = Get-Font 12.5 $false
$script:lines = @()
$script:totalWords = 0
function Update-Lines {
    $script:lines = @()
    $script:totalWords = 0
    if (-not $script:hasSub) { return }
    $bmp = New-Object System.Drawing.Bitmap(1, 1)
    $mg = [System.Drawing.Graphics]::FromImage($bmp)
    $mfmt = New-Object System.Drawing.StringFormat
    $mfmt.FormatFlags = [System.Drawing.StringFormatFlags]::DirectionRightToLeft
    # Wrap 16px inside the safe area so first/last words never clip.
    $maxW = $script:bubbleW - 2 * $script:padX - 16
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
}
Update-Lines
$script:revealed = $script:totalWords
if ($script:typeSeconds -gt 0) { $script:revealed = 0 }
$script:startedAt = [DateTime]::UtcNow
$script:phase = 0

function Get-RevealedLines {
    $remaining = $script:revealed
    $draw = @()
    foreach ($line in $script:lines) {
        if ($remaining -le 0) { break }
        $words = $line -split ' '
        $take = [Math]::Min($remaining, $words.Count)
        $draw += ($words[0..($take - 1)] -join ' ')
        $remaining -= $take
    }
    return $draw
}
function Get-CardHeight { param([int]$LineCount)
    $vis = [Math]::Max(1, [Math]::Min($LineCount, $script:maxLines))
    return $script:padTop + $vis * $script:lineHeight + $script:padBottom
}
$script:cardH = Get-CardHeight 1
if ($script:hasSub) {
    # Pre-sized to final text: fixed geometry during typewriter.
    $script:cardH = Get-CardHeight $script:lines.Count
}

$screen = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
$script:bottomY = $screen.Y + $screen.Height - 28
$script:leftX = $screen.X + [int](($screen.Width - $script:pillW) / 2)
$script:pillTopY = $script:bottomY - $script:pillH
$script:bubbleBottomY = $script:pillTopY - $script:gapY

function New-GlassForm { param([int]$Wid, [int]$Hei)
    $f = New-Object System.Windows.Forms.Form
    $f.FormBorderStyle = 'None'
    $f.ShowInTaskbar = $false
    $f.TopMost = $true
    $f.AutoScaleMode = 'None'
    try {
        $setStyle = $f.GetType().GetMethod('SetStyle',
            [System.Reflection.BindingFlags]'NonPublic,Instance')
        $styles = [System.Windows.Forms.ControlStyles]::AllPaintingInWmPaint -bor
            [System.Windows.Forms.ControlStyles]::OptimizedDoubleBuffer -bor
            [System.Windows.Forms.ControlStyles]::UserPaint
        [void]$setStyle.Invoke($f, @($styles, $true))
    } catch {}
    $f.BackColor = [System.Drawing.Color]::FromArgb(11, 18, 32)
    $f.ClientSize = New-Object System.Drawing.Size($Wid, $Hei)
    $f.StartPosition = 'Manual'
    return $f
}
function Paint-GlassBody { param($G, [int]$Wid, [int]$Hei, [float]$Rad,
                                 [int]$TopA, [int]$BotA)
    $body = New-RoundedPath 0.75 0.75 ($Wid - 1.5) ($Hei - 1.5) ($Rad - 0.75)
    $G.SetClip($body)
    $gradRect = New-Object System.Drawing.RectangleF(0, 0, $Wid, $Hei)
    $grad = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        $gradRect,
        [System.Drawing.Color]::FromArgb($TopA, 26, 39, 62),
        [System.Drawing.Color]::FromArgb($BotA, 10, 16, 30), 90.0)
    $G.FillRectangle($grad, 0, 0, $Wid, $Hei)
    $sheenRect = New-Object System.Drawing.RectangleF(0, 0, $Wid, ($Hei * 0.55))
    $sheen = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        $sheenRect,
        [System.Drawing.Color]::FromArgb(34, 255, 255, 255),
        [System.Drawing.Color]::FromArgb(0, 255, 255, 255), 90.0)
    $G.FillRectangle($sheen, $sheenRect)
    $grad.Dispose(); $sheen.Dispose()
    return $body
}
function Paint-Border { param($G, [int]$Wid, [int]$Hei, [float]$Rad)
    $path = New-RoundedPath 0.75 0.75 ($Wid - 1.5) ($Hei - 1.5) ($Rad - 0.75)
    $pen = New-Object System.Drawing.Pen(
        [System.Drawing.Color]::FromArgb(150, 255, 226, 170), 1.2)
    $G.DrawPath($pen, $path)
    $pen.Dispose(); $path.Dispose()
}
function Init-Graphics { param($G)
    $G.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $G.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $G.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
    $G.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
}



function Paint-SoftShadow { param($G, [int]$Wid, [int]$Hei, [float]$Rad)
    # Layered translucent rounded rects = soft drop shadow, painted
    # once into the cached background (never per frame).
    for ($i = 10; $i -ge 1; $i--) {
        $alpha = [int](7 + (10 - $i) * 3)
        $brush = New-Object System.Drawing.SolidBrush(
            [System.Drawing.Color]::FromArgb($alpha, 0, 0, 0))
        $path = New-RoundedPath (-$i) (-$i + 4) ($Wid + 2 * $i) `
            ($Hei + 2 * $i) ($Rad + $i)
        $G.FillPath($brush, $path)
        $path.Dispose(); $brush.Dispose()
    }
}

# --- Cached background bitmaps: rendered once per state/size, then
# blitted every frame. Rounded edges are drawn a single time with
# anti-aliasing and never redrawn, so they cannot shimmer. ---
$script:pillBg = $null
$script:bubbleBg = $null
function Build-PillBg {
    if ($script:pillBg) { $script:pillBg.Dispose() }
    $bmp = New-Object System.Drawing.Bitmap(
        ($script:pillW + 2 * $script:shadowPad),
        ($script:pillH + 2 * $script:shadowPad))
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    Init-Graphics $g
    $g.TranslateTransform($script:shadowPad, $script:shadowPad)
    Paint-SoftShadow $g $script:pillW $script:pillH $script:pillRadius
    $body = Paint-GlassBody $g $script:pillW $script:pillH $script:pillRadius 238 238
    if ($script:robot) {
        $divPen = New-Object System.Drawing.Pen(
            [System.Drawing.Color]::FromArgb(46, 255, 255, 255), 1)
        $g.DrawLine($divPen, $script:dividerX, 16, $script:dividerX,
                    ($script:pillH - 16))
        $divPen.Dispose()
        $ry = [int](($script:pillH - $script:robotSize) / 2)
        $g.DrawImage($script:robot, $script:robotX, $ry,
                     $script:robotSize, $script:robotSize)
    }
    $g.ResetClip()
    Paint-Border $g $script:pillW $script:pillH $script:pillRadius
    $body.Dispose()
    $g.Dispose()
    $script:pillBg = $bmp
}
function Build-BubbleBg {
    if ($script:bubbleBg) { $script:bubbleBg.Dispose() }
    $bmp = New-Object System.Drawing.Bitmap(
        ($script:bubbleW + 2 * $script:shadowPad),
        ($script:bubbleFormH + 2 * $script:shadowPad))
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    Init-Graphics $g
    $g.TranslateTransform($script:shadowPad, $script:shadowPad)
    $g.TranslateTransform(0, (Get-CardTop))
    Paint-SoftShadow $g $script:bubbleW ([int]$script:cardH) $script:bubbleRadius
    $cardHei = [int]$script:cardH
    $tailBrush = New-Object System.Drawing.SolidBrush(
        [System.Drawing.Color]::FromArgb(238, 13, 20, 36))
    $tail = New-Object System.Drawing.Drawing2D.GraphicsPath
    $pts = @(
        (New-Object System.Drawing.PointF(($script:tailCx - 11), ($cardHei - 3))),
        (New-Object System.Drawing.PointF(($script:tailCx + 11), ($cardHei - 3))),
        (New-Object System.Drawing.PointF($script:tailCx, ($cardHei + $script:tailH - 1))))
    $tail.AddPolygon($pts)
    $g.FillPath($tailBrush, $tail)
    $tailPen = New-Object System.Drawing.Pen(
        [System.Drawing.Color]::FromArgb(120, 255, 226, 170), 1.1)
    $g.DrawLine($tailPen, ($script:tailCx - 11), ($cardHei - 2),
                $script:tailCx, ($cardHei + $script:tailH - 1))
    $g.DrawLine($tailPen, $script:tailCx, ($cardHei + $script:tailH - 1),
                ($script:tailCx + 11), ($cardHei - 2))
    $tailPen.Dispose(); $tailBrush.Dispose(); $tail.Dispose()
    $body = Paint-GlassBody $g $script:bubbleW $cardHei $script:bubbleRadius 240 240
    $g.ResetClip()
    Paint-Border $g $script:bubbleW $cardHei $script:bubbleRadius
    $body.Dispose()
    $g.Dispose()
    $script:bubbleBg = $bmp
}

# --- Base pill: fixed, robot + live state + waveform. ---
$pill = New-GlassForm ($script:pillW + 2 * $script:shadowPad) `
    ($script:pillH + 2 * $script:shadowPad)
$pill.Location = New-Object System.Drawing.Point(
    ($script:leftX - $script:shadowPad),
    ($script:pillTopY - $script:shadowPad))
$rp = New-RoundedPath 0 0 ($script:pillW + 2 * $script:shadowPad) `
    ($script:pillH + 2 * $script:shadowPad) ($script:pillRadius + $script:shadowPad)
$pill.Region = New-Object System.Drawing.Region($rp)
$rp.Dispose()
$pill.Add_Paint({
    $g = $_.Graphics
    Init-Graphics $g
    if (-not $script:pillBg) { Build-PillBg }
    $g.DrawImage($script:pillBg, 0, 0)
    $g.TranslateTransform($script:shadowPad, $script:shadowPad)
    # Waveform bars far left, gently animated while active.
    $brush = New-Object System.Drawing.SolidBrush($script:accent)
    $base = @(8, 18, 28, 14, 22, 10)
    for ($i = 0; $i -lt $base.Count; $i++) {
        $bh = $base[$i]
        if ($script:state -in @('listening','answering','searching',
            'browsing','thinking','executing','opening')) {
            $bh = [int]($bh * (0.72 + 0.28 *
                [Math]::Sin($script:phase + $i * 1.1)))
            if ($bh -lt 5) { $bh = 5 }
        }
        $x = 28 + $i * 9
        $y = [int](($script:pillH - $bh) / 2)
        $bar = New-RoundedPath $x $y 5 $bh 2.5
        $g.FillPath($brush, $bar)
        $bar.Dispose()
    }
    $brush.Dispose()
    $fmt = New-Object System.Drawing.StringFormat
    $fmt.FormatFlags = [System.Drawing.StringFormatFlags]::DirectionRightToLeft
    $fmt.Alignment = [System.Drawing.StringAlignment]::Near
    $fmt.LineAlignment = [System.Drawing.StringAlignment]::Center
    $fmt.Trimming = [System.Drawing.StringTrimming]::EllipsisCharacter
    $labelBrush = New-Object System.Drawing.SolidBrush($script:labelColor)
    $labelRect = New-Object System.Drawing.RectangleF(
        $script:labelLeft, 6,
        ($script:labelRight - $script:labelLeft), ($script:pillH - 12))
    $g.DrawString($script:label, $script:labelFont, $labelBrush,
                  $labelRect, $fmt)
    $labelBrush.Dispose(); $fmt.Dispose()
})
$pill.Add_Shown({ Enable-Glass $pill })

# --- Message bubble: separate glass card above the pill. ---
$bubble = $null
$script:bubbleFormH = [int]((Get-CardHeight $script:maxLines) + $script:tailH)
$script:regionCardH = -1
function Get-CardTop { return [int]($script:bubbleFormH - $script:tailH - $script:cardH) }
function Set-BubbleGeometry {
    # Form size/location NEVER change (no resize flicker). Only the
    # region follows the growing card, throttled to 4px steps.
    if ([Math]::Abs($script:cardH - $script:regionCardH) -lt 4 -and
        $script:regionCardH -ge 0) { return }
    $script:regionCardH = $script:cardH
    $topY = Get-CardTop
    $cardPath = New-RoundedPath 0 ($topY) `
        ($script:bubbleW + 2 * $script:shadowPad) `
        ($script:cardH + 2 * $script:shadowPad) `
        ($script:bubbleRadius + $script:shadowPad)
    $region = New-Object System.Drawing.Region($cardPath)
    $tail = New-Object System.Drawing.Drawing2D.GraphicsPath
    $pts = @(
        (New-Object System.Drawing.PointF(($script:shadowPad + $script:tailCx - 11), ($topY + $script:shadowPad + $script:cardH - 2))),
        (New-Object System.Drawing.PointF(($script:shadowPad + $script:tailCx + 11), ($topY + $script:shadowPad + $script:cardH - 2))),
        (New-Object System.Drawing.PointF(($script:shadowPad + $script:tailCx), ($topY + $script:shadowPad + $script:cardH + $script:tailH - 1))))
    $tail.AddPolygon($pts)
    $region.Union($tail)
    $old = $bubble.Region
    $bubble.Region = $region
    if ($old) { $old.Dispose() }
    $cardPath.Dispose(); $tail.Dispose()
}
if ($true) {
    $bubble = New-GlassForm ($script:bubbleW + 2 * $script:shadowPad) `
        ($script:bubbleFormH + 2 * $script:shadowPad)
    $bubble.Location = New-Object System.Drawing.Point(
        ($script:leftX - $script:shadowPad),
        ($script:bubbleBottomY - $script:bubbleFormH - $script:shadowPad))
    Set-BubbleGeometry
    $bubble.Add_Paint({
        $g = $_.Graphics
        Init-Graphics $g
        if (-not $script:bubbleBg) { Build-BubbleBg }
        $g.DrawImage($script:bubbleBg, 0, 0)
        $g.TranslateTransform($script:shadowPad, $script:shadowPad)
        $g.TranslateTransform(0, (Get-CardTop))
        $fmt = New-Object System.Drawing.StringFormat
        $fmt.FormatFlags = [System.Drawing.StringFormatFlags]::DirectionRightToLeft
        $fmt.Alignment = [System.Drawing.StringAlignment]::Near
        $fmt.Trimming = [System.Drawing.StringTrimming]::EllipsisCharacter
        $textLeft = $script:padX
        $textW = $script:bubbleW - 2 * $script:padX
        $drawLines = @(Get-RevealedLines)
        $scrolled = $drawLines.Count -gt $script:maxLines
        if ($scrolled) {
            $drawLines = $drawLines[($drawLines.Count - $script:maxLines)..($drawLines.Count - 1)]
        }
        if ($drawLines.Count -eq 0) { $drawLines = @('') }
        for ($i = 0; $i -lt $drawLines.Count; $i++) {
            $alpha = 255
            if ($scrolled -and $i -eq 0) { $alpha = 110 }
            $brush = New-Object System.Drawing.SolidBrush(
                [System.Drawing.Color]::FromArgb($alpha, $script:ink.R,
                    $script:ink.G, $script:ink.B))
            $rect = New-Object System.Drawing.RectangleF(
                $textLeft, ($script:padTop + $i * $script:lineHeight),
                $textW, $script:lineHeight)
            if ($drawLines[$i]) {
                $g.DrawString($drawLines[$i], $script:subFont, $brush, $rect, $fmt)
            }
            $brush.Dispose()
        }
        if ($script:typeSeconds -gt 0 -and
            $script:revealed -lt $script:totalWords) {
            $last = $drawLines[$drawLines.Count - 1]
            $lw = 0
            if ($last) {
                $lw = $g.MeasureString($last, $script:subFont, 10000, $fmt).Width
            }
            $cx = $script:bubbleW - $script:padX - $lw - 8
            $cy = $script:padTop + ($drawLines.Count - 1) * $script:lineHeight + 3
            $caretBrush = New-Object System.Drawing.SolidBrush($script:gold)
            $caret = New-RoundedPath $cx $cy 3 16 1.5
            $g.FillPath($caretBrush, $caret)
            $caret.Dispose(); $caretBrush.Dispose()
        }
        $fmt.Dispose()
    })
    $bubble.Add_Shown({ Enable-Glass $bubble })
}

$script:lifeSeconds = $seconds
$script:visible = $true
function Apply-StateUpdate { param($Data)
    $script:state = [string]$Data.state
    $script:label = [string]$Data.label
    $script:sub = [string]$Data.sub
    $script:hasSub = -not [string]::IsNullOrWhiteSpace($script:sub)
    $script:lifeSeconds = [double]$Data.seconds
    $script:typeSeconds = [double]$Data.typewriter_seconds
    Update-Accent
    Update-Lines
    $script:revealed = $script:totalWords
    if ($script:typeSeconds -gt 0) { $script:revealed = 0 }
    if ($script:hasSub) {
        $script:cardH = Get-CardHeight $script:lines.Count
    }
    $script:regionCardH = -1
    Set-BubbleGeometry
    Build-PillBg
    Build-BubbleBg
    $script:startedAt = [DateTime]::UtcNow
    if (-not $script:visible) {
        $pill.Show()
        $script:visible = $true
    }
    if ($script:hasSub) { if (-not $bubble.Visible) { $bubble.Show() } }
    else { if ($bubble.Visible) { $bubble.Hide() } }
    $pill.Invalidate()
    if ($bubble.Visible) { $bubble.Invalidate() }
}
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 50
$timer.Add_Tick({
    # Persistent mode: pick up state updates without recreating windows.
    if ($script:stateFile -and (Test-Path $script:stateFile)) {
        try {
            $stamp = (Get-Item $script:stateFile).LastWriteTimeUtc
            if ($stamp -ne $script:stateStamp) {
                $script:stateStamp = $stamp
                $raw = Get-Content $script:stateFile -Raw -Encoding UTF8
                if ($raw) { Apply-StateUpdate ($raw | ConvertFrom-Json) }
            }
        } catch {}
    }
    $elapsed = ([DateTime]::UtcNow - $script:startedAt).TotalSeconds
    if ($elapsed -ge $script:lifeSeconds) {
        if ($script:stateFile) {
            # Stay alive hidden for the next update: no recreate flash.
            if ($script:visible) {
                $bubble.Hide(); $pill.Hide()
                $script:visible = $false
            }
            return
        }
        $timer.Stop()
        if ($bubble) { $bubble.Close() }
        $pill.Close()
        return
    }
    if (-not $script:visible) { return }
    $script:phase += 0.22
    # Partial invalidation: waveform strip only, never the whole pill.
    $waveRect = New-Object System.Drawing.Rectangle((20 + $script:shadowPad), (12 + $script:shadowPad), 72, 40)
    $pill.Invalidate($waveRect)
    if ($bubble -and $bubble.Visible) {
        $dirty = $false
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
        # Geometry fixed (pre-sized): typewriter repaints text only.
        if ($dirty) {
            # Text/card area only.
            $topY = Get-CardTop
            $cardRect = New-Object System.Drawing.Rectangle(
                $script:shadowPad,
                [Math]::Max(0, ($topY + $script:shadowPad - 4)),
                $script:bubbleW,
                ([int]$script:cardH + $script:tailH + 8))
            $bubble.Invalidate($cardRect)
        }
    }
})
$timer.Start()
if ($bubble -and $script:hasSub) { $bubble.Show() }
[void]$pill.ShowDialog()
if ($bubble -and -not $bubble.IsDisposed) { $bubble.Close() }
if ($script:robot) { $script:robot.Dispose() }
exit 0
