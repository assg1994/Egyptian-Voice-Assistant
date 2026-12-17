# Arabic RTL confirmation dialog for the wake service. Pure ASCII file:
# all Arabic text arrives via environment variables from Python.
# Exit codes: 0 = yes button, 2 = no button / closed, 3 = timeout.
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$title = $env:VA_CONFIRM_TITLE
$text = $env:VA_CONFIRM_TEXT
$timeout = 15
if ($env:VA_CONFIRM_TIMEOUT) { $timeout = [int]$env:VA_CONFIRM_TIMEOUT }
# Button labels come from base64 so this file stays pure ASCII.
function From-B64 { param([string]$Value)
    return [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Value)) }
$yesText = From-B64 '2KrZhdin2YU='        # tamam
$noText = From-B64 '2KXZhNi62KfYoQ=='     # ilghaa

$form = New-Object System.Windows.Forms.Form
$form.Text = $title
$form.RightToLeft = [System.Windows.Forms.RightToLeft]::Yes
$form.RightToLeftLayout = $true
$form.TopMost = $true
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.Width = 520
$form.Height = 240
$form.BackColor = [System.Drawing.Color]::FromArgb(11, 18, 32)

$label = New-Object System.Windows.Forms.Label
$label.Text = $text
$label.RightToLeft = [System.Windows.Forms.RightToLeft]::Yes
$label.TextAlign = 'MiddleRight'
$label.Font = New-Object System.Drawing.Font('Segoe UI', 14)
$label.ForeColor = [System.Drawing.Color]::FromArgb(245, 240, 230)
$label.SetBounds(20, 20, 465, 110)
$form.Controls.Add($label)

$script:result = 2
$yes = New-Object System.Windows.Forms.Button
$yes.Text = $yesText
$yes.Font = New-Object System.Drawing.Font('Segoe UI', 13, [System.Drawing.FontStyle]::Bold)
$yes.SetBounds(270, 150, 110, 42)
$yes.BackColor = [System.Drawing.Color]::FromArgb(212, 175, 55)
$yes.ForeColor = [System.Drawing.Color]::FromArgb(11, 18, 32)
$yes.FlatStyle = 'Flat'
$yes.Add_Click({ $script:result = 0; $form.Close() })
$form.Controls.Add($yes)

$no = New-Object System.Windows.Forms.Button
$no.Text = $noText
$no.Font = New-Object System.Drawing.Font('Segoe UI', 13)
$no.SetBounds(140, 150, 110, 42)
$no.BackColor = [System.Drawing.Color]::FromArgb(40, 50, 70)
$no.ForeColor = [System.Drawing.Color]::FromArgb(245, 240, 230)
$no.FlatStyle = 'Flat'
$no.Add_Click({ $script:result = 2; $form.Close() })
$form.Controls.Add($no)

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = $timeout * 1000
$timer.Add_Tick({ $script:result = 3; $timer.Stop(); $form.Close() })
$timer.Start()

[void]$form.ShowDialog()
exit $script:result
