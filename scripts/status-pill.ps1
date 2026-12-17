# Small voice-first status pill (direction B: beta3 el AI gold/navy).
# Pure ASCII: Arabic text arrives via environment variables from Python.
# Env: VA_PILL_LABEL, VA_PILL_SUB, VA_PILL_STATE, VA_PILL_SECONDS, VA_ICON
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$label = $env:VA_PILL_LABEL
$sub = $env:VA_PILL_SUB
$state = $env:VA_PILL_STATE
$seconds = 4
if ($env:VA_PILL_SECONDS) { $seconds = [double]$env:VA_PILL_SECONDS }

# DESIGN.md tokens: Ocean dark surface, Warm amber accent, Teal accent.
$bg = [System.Drawing.Color]::FromArgb(11, 16, 23)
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
$width = 560
$height = 76
if ($sub) { $height = 104 }
$form.Width = $width
$form.Height = $height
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
    $pen = New-Object System.Drawing.Pen($accent, 2)
    $_.Graphics.SmoothingMode = 'AntiAlias'
    $_.Graphics.DrawPath($pen, $path)
})

$textRight = $width - 96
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
    $pic.SetBounds($width - 84, [int](($height - 60) / 2), 60, 60)
    $form.Controls.Add($pic)
} else {
    $textRight = $width - 40
}

$labelBox = New-Object System.Windows.Forms.Label
$labelBox.Text = $label
$labelBox.Font = Get-Font 15 $true
$labelBox.ForeColor = $ink
$labelBox.BackColor = [System.Drawing.Color]::Transparent
$labelBox.RightToLeft = [System.Windows.Forms.RightToLeft]::Yes
$labelBox.TextAlign = 'MiddleRight'
$labelBox.SetBounds(120, 8, ($textRight - 120), 40)
$form.Controls.Add($labelBox)

if ($sub) {
    $subBox = New-Object System.Windows.Forms.Label
    $subBox.Text = $sub
    $subBox.Font = Get-Font 11 $false
    $subBox.ForeColor = $dim
    $subBox.BackColor = [System.Drawing.Color]::Transparent
    $subBox.RightToLeft = [System.Windows.Forms.RightToLeft]::Yes
    $subBox.TextAlign = 'MiddleRight'
    $subBox.SetBounds(120, 50, ($textRight - 120), 40)
    $form.Controls.Add($subBox)
}

# Waveform bars, left side, accent coloured.
$form.Add_Paint({
    $brush = New-Object System.Drawing.SolidBrush($accent)
    $heights = @(10, 22, 34, 18, 28, 14, 24, 12, 20)
    for ($i = 0; $i -lt $heights.Count; $i++) {
        $bh = $heights[$i]
        $x = 34 + $i * 10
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
