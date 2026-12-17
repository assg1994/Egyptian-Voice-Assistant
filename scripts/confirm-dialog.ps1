# Arabic RTL confirmation dialog - FALLBACK/accessibility only.
# Default flow is voice-first: spoken question + spoken tamam/laa + pill.
# Direction B visuals: beta3 el AI gold on navy, borderless rounded card,
# no white title bar. Pure ASCII: Arabic arrives via env / base64 labels.
# Exit codes: 0 = yes, 2 = no / closed, 3 = timeout.
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$title = $env:VA_CONFIRM_TITLE
$text = $env:VA_CONFIRM_TEXT
$timeout = 15
if ($env:VA_CONFIRM_TIMEOUT) { $timeout = [int]$env:VA_CONFIRM_TIMEOUT }
function From-B64 { param([string]$Value)
    return [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Value)) }
$yesText = From-B64 '2KrZhdin2YU='        # tamam
$noText = From-B64 '2KXZhNi62KfYoQ=='     # ilghaa

# DESIGN.md tokens: Ocean dark bg/surface, Warm amber, Warm ink.
$bg = [System.Drawing.Color]::FromArgb(11, 16, 23)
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
    $pen = New-Object System.Drawing.Pen($gold, 2)
    $_.Graphics.SmoothingMode = 'AntiAlias'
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
$yes.ForeColor = [System.Drawing.Color]::FromArgb(11, 16, 23)
$yes.FlatStyle = 'Flat'
$yes.FlatAppearance.BorderSize = 0
Set-Rounded $yes 26
$yes.Add_Click({ $script:result = 0; $form.Close() })
$form.Controls.Add($yes)

$no = New-Object System.Windows.Forms.Button
$no.Text = $noText
$no.Font = Get-Font 14 $false
$no.SetBounds(72, 188, 196, 52)
$no.BackColor = $bg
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

[void]$form.ShowDialog()
exit $script:result
