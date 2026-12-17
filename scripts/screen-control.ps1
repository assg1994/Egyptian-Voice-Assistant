# Screen-aware desktop control helper (Ahmed 2026-12-17).
# Pure ASCII on purpose: Arabic text arrives via the JSON spec file.
# Actions: describe | type | send | click | scroll | keys | windows
# Everything is local: UIA accessibility tree + Windows OCR, no upload.
param(
  [Parameter(Mandatory=$true)][string]$Action,
  [Parameter(Mandatory=$true)][string]$JsonFile,
  [Parameter(Mandatory=$true)][string]$OutFile
)
$ErrorActionPreference = "Stop"
$spec = Get-Content -Raw -Encoding UTF8 $JsonFile | ConvertFrom-Json

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

if (-not ("VaScreen.Native" -as [type])) {
  Add-Type -Namespace VaScreen -Name Native -MemberDefinition @"
[DllImport("user32.dll")] public static extern System.IntPtr GetForegroundWindow();
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(System.IntPtr hWnd);
[DllImport("user32.dll")] public static extern bool IsWindowVisible(System.IntPtr hWnd);
[DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowTextW(System.IntPtr hWnd, System.Text.StringBuilder text, int count);
[DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(System.IntPtr hWnd, out uint pid);
[DllImport("user32.dll")] public static extern void mouse_event(uint flags, int dx, int dy, int data, System.IntPtr extra);
[DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
[DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, System.IntPtr extra);
[DllImport("user32.dll")] public static extern bool ShowWindow(System.IntPtr hWnd, int cmd);
[DllImport("user32.dll")] public static extern bool IsZoomed(System.IntPtr hWnd);
[DllImport("user32.dll")] public static extern bool IsIconic(System.IntPtr hWnd);
public delegate bool EnumProc(System.IntPtr hWnd, System.IntPtr lParam);
[DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, System.IntPtr lParam);
"@
}

function Get-WindowTitle([IntPtr]$h) {
  $sb = New-Object System.Text.StringBuilder 512
  [void][VaScreen.Native]::GetWindowTextW($h, $sb, 512)
  return $sb.ToString()
}
function Get-WindowInfo([IntPtr]$h) {
  $pidVal = [uint32]0
  [void][VaScreen.Native]::GetWindowThreadProcessId($h, [ref]$pidVal)
  $procName = ""
  try { $procName = (Get-Process -Id $pidVal -ErrorAction Stop).ProcessName } catch {}
  return @{ hwnd = $h.ToInt64(); title = (Get-WindowTitle $h);
            pid = [int]$pidVal; process = $procName }
}
function Get-VisibleWindows {
  $list = New-Object System.Collections.ArrayList
  $cb = [VaScreen.Native+EnumProc]{
    param($h, $l)
    if ([VaScreen.Native]::IsWindowVisible($h)) {
      $t = Get-WindowTitle $h
      if ($t) { [void]$list.Add((Get-WindowInfo $h)) }
    }
    return $true
  }
  [void][VaScreen.Native]::EnumWindows($cb, [IntPtr]::Zero)
  return $list
}
function Find-Window([string]$needle) {
  if (-not $needle) { return $null }
  $n = $needle.ToLower()
  foreach ($w in (Get-VisibleWindows)) {
    if ($w.title.ToLower().Contains($n) -or
        $w.process.ToLower().Contains($n)) { return $w }
  }
  return $null
}
function Focus-Window($w) {
  if ($null -eq $w) { return $false }
  $h = [IntPtr]$w.hwnd
  # Ahmed live bug 2026-12-17: Muse was fullscreen/maximized and
  # ShowWindow(SW_RESTORE=9) shrank it.  Never restore a maximized
  # window; only un-minimize.  If anything shrinks it, re-maximize.
  $wasZoomed = [VaScreen.Native]::IsZoomed($h)
  foreach ($try in 1..3) {
    # Alt-key trick: Windows lets a process that just sent input
    # bring another window to the foreground.
    [VaScreen.Native]::keybd_event(0x12, 0, 0, [IntPtr]::Zero)
    [VaScreen.Native]::keybd_event(0x12, 0, 2, [IntPtr]::Zero)
    # Alt alone activates the menu bar; Esc leaves menu mode.
    [VaScreen.Native]::keybd_event(0x1B, 0, 0, [IntPtr]::Zero)
    [VaScreen.Native]::keybd_event(0x1B, 0, 2, [IntPtr]::Zero)
    if ([VaScreen.Native]::IsIconic($h)) {
      [void][VaScreen.Native]::ShowWindow($h, 9)  # SW_RESTORE, minimized only
    }
    [void][VaScreen.Native]::SetForegroundWindow($h)
    Start-Sleep -Milliseconds 450
    if ($wasZoomed -and -not [VaScreen.Native]::IsZoomed($h)) {
      [void][VaScreen.Native]::ShowWindow($h, 3)  # SW_MAXIMIZE, undo shrink
      Start-Sleep -Milliseconds 300
    }
    if ([VaScreen.Native]::GetForegroundWindow().ToInt64() -eq $w.hwnd) {
      return $true
    }
  }
  return $false
}

function Get-ElementValue($el) {
  if ($null -eq $el) { return $null }
  try {
    return $el.GetCurrentPattern(
      [System.Windows.Automation.ValuePattern]::Pattern).Current.Value
  } catch {}
  try {
    return $el.GetCurrentPattern(
      [System.Windows.Automation.TextPattern]::Pattern).DocumentRange.GetText(4000)
  } catch {}
  return $null
}

function Find-Composer($root) {
  # The chat composer, NOT the first Edit in the tree: in Muse web the
  # first Edit is the sidebar "Search" box and the composer is the
  # Edit named "Message" at the bottom (proven by UIA probe
  # 2026-12-17).  Score candidates; search/address boxes are excluded.
  if ($null -eq $root) { return $null }
  $best = $null; $bestScore = -1
  $queue = New-Object System.Collections.Queue
  $queue.Enqueue($root); $seen = 0
  while ($queue.Count -gt 0 -and $seen -lt 2000) {
    $el = $queue.Dequeue(); $seen++
    try {
      $cur = $el.Current
      $type = $cur.ControlType.ProgrammaticName -replace "ControlType\.", ""
      if ($type -in @("Edit", "Document") -and $cur.IsKeyboardFocusable -and
          -not $cur.IsOffscreen) {
        $name = [string]$cur.Name
        $rect = $cur.BoundingRectangle
        $excluded = $name -match "(?i)^(search|\u0628\u062d\u062b|address|url|find)$"
        if (-not $excluded -and $rect.Width -gt 80) {
          $score = [int]$rect.Y
          if ($name -match "(?i)message|\u0631\u0633\u0627\u0644|\u0627\u0643\u062a\u0628|type a|chat") { $score += 100000 }
          if ($type -eq "Edit") { $score += 5000 }
          if ($score -gt $bestScore) { $bestScore = $score; $best = $el }
        }
      }
      $child = $script:Walker.GetFirstChild($el)
      while ($null -ne $child) {
        $queue.Enqueue($child)
        $child = $script:Walker.GetNextSibling($child)
      }
    } catch {}
  }
  return $best
}

function Find-SendButton($root, $labels) {
  # Exact-name Button only (the Muse composer container is also a
  # Button whose name CONTAINS "Send" - never invoke that).
  if ($null -eq $root) { return $null }
  $queue = New-Object System.Collections.Queue
  $queue.Enqueue($root); $seen = 0
  while ($queue.Count -gt 0 -and $seen -lt 2000) {
    $el = $queue.Dequeue(); $seen++
    try {
      $cur = $el.Current
      $type = $cur.ControlType.ProgrammaticName -replace "ControlType\.", ""
      if ($type -eq "Button" -and $cur.IsEnabled -and -not $cur.IsOffscreen -and
          $labels -contains $cur.Name) { return $el }
      $child = $script:Walker.GetFirstChild($el)
      while ($null -ne $child) {
        $queue.Enqueue($child)
        $child = $script:Walker.GetNextSibling($child)
      }
    } catch {}
  }
  return $null
}

function Wait-ComposerCleared($root, [string]$text) {
  foreach ($i in 1..8) {
    Start-Sleep -Milliseconds 300
    $comp = Find-Composer $root
    $val = Get-ElementValue $comp
    if ([string]::IsNullOrWhiteSpace($val)) { return $true }
    if ($text -and -not $val.Contains($text)) { return $true }
  }
  return $false
}

$script:AE = [System.Windows.Automation.AutomationElement]
$script:Walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker

function Get-UiaRoot([IntPtr]$h) {
  try { return $script:AE::FromHandle($h) } catch { return $null }
}
function Get-Elements($root, [int]$maxNodes = 500) {
  $out = New-Object System.Collections.ArrayList
  if ($null -eq $root) { return $out }
  $queue = New-Object System.Collections.Queue
  $queue.Enqueue($root)
  $seen = 0
  while ($queue.Count -gt 0 -and $seen -lt $maxNodes) {
    $el = $queue.Dequeue(); $seen++
    try {
      $cur = $el.Current
      $name = $cur.Name
      if ($name -and -not $cur.IsOffscreen) {
        $rect = $cur.BoundingRectangle
        [void]$out.Add(@{
          name = $name
          type = ($cur.ControlType.ProgrammaticName -replace "ControlType\.", "")
          x = [int]($rect.X + $rect.Width / 2)
          y = [int]($rect.Y + $rect.Height / 2)
          enabled = [bool]$cur.IsEnabled
        })
      }
      $child = $script:Walker.GetFirstChild($el)
      while ($null -ne $child) {
        $queue.Enqueue($child)
        $child = $script:Walker.GetNextSibling($child)
      }
    } catch {}
  }
  return $out
}
function Get-FocusedInfo {
  try {
    $f = $script:AE::FocusedElement
    if ($null -eq $f) { return $null }
    $cur = $f.Current
    $value = $null
    try {
      $vp = $f.GetCurrentPattern(
        [System.Windows.Automation.ValuePattern]::Pattern)
      $value = $vp.Current.Value
    } catch {}
    if ($null -eq $value) {
      try {
        $tp = $f.GetCurrentPattern(
          [System.Windows.Automation.TextPattern]::Pattern)
        $value = $tp.DocumentRange.GetText(2000)
      } catch {}
    }
    return @{ name = $cur.Name
              type = ($cur.ControlType.ProgrammaticName -replace "ControlType\.", "")
              value = $value }
  } catch { return $null }
}
function Invoke-Element($root, [string]$label) {
  # Find by name (contains, case-insensitive); Invoke pattern first,
  # mouse click at element centre as fallback.
  $elements = Get-Elements $root 800
  $needle = $label.ToLower()
  $match = $null
  foreach ($e in $elements) {
    if ($e.name.ToLower() -eq $needle) { $match = $e; break }
  }
  if ($null -eq $match) {
    foreach ($e in $elements) {
      if ($e.name.ToLower().Contains($needle) -and $e.enabled) {
        $match = $e; break
      }
    }
  }
  if ($null -eq $match) { return @{ ok = $false; detail = "not found: $label" } }
  # Re-find the live element for Invoke.
  try {
    $cond = New-Object System.Windows.Automation.PropertyCondition(
      $script:AE::NameProperty, $match.name)
    $live = $root.FindFirst(
      [System.Windows.Automation.TreeScope]::Descendants, $cond)
    if ($null -ne $live) {
      $ip = $live.GetCurrentPattern(
        [System.Windows.Automation.InvokePattern]::Pattern)
      $ip.Invoke()
      return @{ ok = $true; detail = "invoked: $($match.name)";
                name = $match.name }
    }
  } catch {}
  [void][VaScreen.Native]::SetCursorPos($match.x, $match.y)
  Start-Sleep -Milliseconds 120
  [VaScreen.Native]::mouse_event(0x0002, 0, 0, 0, [IntPtr]::Zero)
  [VaScreen.Native]::mouse_event(0x0004, 0, 0, 0, [IntPtr]::Zero)
  return @{ ok = $true; detail = "clicked: $($match.name)"; name = $match.name }
}


function Send-KeyCombo([string]$keys) {
  # Real keybd_event combos: SendKeys ^v types a literal "v" under an
  # Arabic keyboard layout (proven on the LOQ), Ctrl+V must be physical.
  if ($keys -match '^\^([a-zA-Z])$') {
    $vk = [byte][char]($Matches[1].ToUpper())
    [VaScreen.Native]::keybd_event(0x11, 0, 0, [IntPtr]::Zero)
    [VaScreen.Native]::keybd_event($vk, 0, 0, [IntPtr]::Zero)
    Start-Sleep -Milliseconds 60
    [VaScreen.Native]::keybd_event($vk, 0, 2, [IntPtr]::Zero)
    [VaScreen.Native]::keybd_event(0x11, 0, 2, [IntPtr]::Zero)
    return
  }
  [System.Windows.Forms.SendKeys]::SendWait($keys)
}

function Save-Screenshot([string]$path) {
  $bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen
  $bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.CopyFromScreen($bounds.X, $bounds.Y, 0, 0, $bounds.Size)
  $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
  $g.Dispose(); $bmp.Dispose()
  return (Get-Item $path).Length
}

function Invoke-Ocr([string]$path, [string]$langTag) {
  # Windows.Media.Ocr, fully local. Returns array of text lines.
  try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
    [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime] | Out-Null
    [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime] | Out-Null
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() |
      Where-Object { $_.Name -eq "AsTask" -and $_.GetParameters().Count -eq 1 -and
                     $_.GetParameters()[0].ParameterType.Name -eq "IAsyncOperation`1" } |
      Select-Object -First 1
    function Await($op, $type) {
      $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
      $task.Wait(-1) | Out-Null
      return $task.Result
    }
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) `
      ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) `
      ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) `
      ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) `
      ([Windows.Graphics.Imaging.SoftwareBitmap])
    $lang = New-Object Windows.Globalization.Language $langTag
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
    if ($null -eq $engine) { return @() }
    $result = Await ($engine.RecognizeAsync($bitmap)) `
      ([Windows.Media.Ocr.OcrResult])
    return @($result.Lines | ForEach-Object { $_.Text })
  } catch { return @() }
}

$result = @{ ok = $false; action = $Action }
try {
  $fg = [VaScreen.Native]::GetForegroundWindow()
  $fgInfo = Get-WindowInfo $fg
  $result.foreground = $fgInfo

  switch ($Action) {
    "windows" {
      $result.windows = @(Get-VisibleWindows)
      $result.ok = $true
    }
    "describe" {
      $root = Get-UiaRoot $fg
      $elements = Get-Elements $root 500
      $result.buttons = @($elements | Where-Object { $_.type -eq "Button" } |
        Select-Object -First 25 | ForEach-Object { $_.name })
      $result.texts = @($elements | Where-Object {
          $_.type -in @("Text", "Edit", "Document", "Hyperlink", "TabItem",
                         "ListItem", "MenuItem") } |
        Select-Object -First 40 | ForEach-Object { $_.name })
      $result.focused = Get-FocusedInfo
      if ($spec.screenshot) {
        $result.screenshot_bytes = Save-Screenshot $spec.screenshot
        $lines = @()
        $lines += Invoke-Ocr $spec.screenshot "ar-SA"
        $lines += Invoke-Ocr $spec.screenshot "en-US"
        $result.ocr_lines = @($lines | Select-Object -Unique |
          Select-Object -First 60)
      }
      $result.ok = $true
    }
    "type" {
      $target = $null
      if ($spec.window) {
        $target = Find-Window $spec.window
        if ($null -eq $target) {
          $result.detail = "window not found: $($spec.window)"
          break
        }
        if (-not (Focus-Window $target)) {
          $result.detail = "could not focus: $($target.title)"
          break
        }
        $result.foreground = Get-WindowInfo ([VaScreen.Native]::GetForegroundWindow())
      }
      $root = Get-UiaRoot ([VaScreen.Native]::GetForegroundWindow())
      $composer = Find-Composer $root
      if ($null -eq $composer) {
        $result.detail = "no composer found"
        break
      }
      $result.composer_name = $composer.Current.Name
      $before = Get-ElementValue $composer
      $result.composer_before_len = $(if ($before) { $before.Length } else { 0 })
      if (-not [string]::IsNullOrWhiteSpace($before) -and
          -not $before.Contains($spec.text)) {
        # Ahmed's own unsent draft: never type over it or send it.
        $result.detail = "composer not empty"
        break
      }
      $verified = $false; $method = ""
      # 1) UIA SetValue: proven on Muse web (paste into Chrome web
      #    content silently failed in live tests 2026-12-17).  Retry
      #    with a freshly found composer + real click; the element can
      #    go stale when the page re-renders.
      foreach ($attempt in 1..3) {
        if ($verified) { break }
        $composer = Find-Composer $root
        if ($null -eq $composer) { break }
        try {
          $r = $composer.Current.BoundingRectangle
          [void][VaScreen.Native]::SetCursorPos(
            [int]($r.X + $r.Width / 2), [int]($r.Y + $r.Height / 2))
          Start-Sleep -Milliseconds 120
          [VaScreen.Native]::mouse_event(0x0002, 0, 0, 0, [IntPtr]::Zero)
          [VaScreen.Native]::mouse_event(0x0004, 0, 0, 0, [IntPtr]::Zero)
          Start-Sleep -Milliseconds 250
          $composer = Find-Composer $root
          $vp = $composer.GetCurrentPattern(
            [System.Windows.Automation.ValuePattern]::Pattern)
          if ($vp.Current.IsReadOnly) {
            $result.setvalue_error = "composer read-only"
          } else {
            $vp.SetValue($spec.text)
            Start-Sleep -Milliseconds 500
            $val = Get-ElementValue (Find-Composer $root)
            $verified = [bool]($val -and $val.Contains($spec.text))
            if ($verified) { $method = "setvalue" }
          }
        } catch { $result.setvalue_error = $_.Exception.Message }
      }
      # 2) Clipboard paste fallback, also verified.
      if (-not $verified) {
        $oldClip = $null
        try { $oldClip = Get-Clipboard -Raw } catch {}
        Set-Clipboard -Value $spec.text
        Start-Sleep -Milliseconds 120
        Send-KeyCombo "^v"
        Start-Sleep -Milliseconds 500
        $val = Get-ElementValue (Find-Composer $root)
        $verified = [bool]($val -and $val.Contains($spec.text))
        if ($verified) { $method = "paste" }
        if ($null -ne $oldClip) {
          try { Set-Clipboard -Value $oldClip } catch {}
          $result.clipboard_restored = $true
        }
      }
      $result.verified = $verified
      $result.method = $method
      $result.focused_after = Get-FocusedInfo
      # Honest: ok ONLY when the text is really in the composer.
      $result.ok = $verified
      $result.detail = $(if ($verified) { "typed via $method, verified" }
                         else { "type not verified" })
    }
    "send" {
      if ($spec.window) {
        $target = Find-Window $spec.window
        if ($null -eq $target) {
          $result.detail = "window not found: $($spec.window)"; break
        }
        if (-not (Focus-Window $target)) {
          # Never press Enter/send in the wrong window.
          $result.detail = "could not focus: $($target.title)"; break
        }
        $result.foreground = Get-WindowInfo ([VaScreen.Native]::GetForegroundWindow())
      }
      $root = Get-UiaRoot ([VaScreen.Native]::GetForegroundWindow())
      $composer = Find-Composer $root
      if ($null -eq $composer) {
        $result.detail = "no composer found"; break
      }
      $result.composer_name = $composer.Current.Name
      $before = Get-ElementValue $composer
      if ([string]::IsNullOrWhiteSpace($before)) {
        $result.detail = "composer empty, nothing to send"; break
      }
      if ($spec.text -and -not $before.Contains($spec.text)) {
        # Composer holds something else (Ahmed's own draft): do not
        # send it under a false claim.
        $result.detail = "composer mismatch"; break
      }
      $labels = @($spec.send_labels)
      $cleared = $false; $method = ""
      # 1) Click the real Send button (Invoke), verify cleared.
      $btn = Find-SendButton $root $labels
      if ($null -ne $btn) {
        try {
          $btn.GetCurrentPattern(
            [System.Windows.Automation.InvokePattern]::Pattern).Invoke()
          $method = "invoke-send"
          $cleared = Wait-ComposerCleared $root $spec.text
        } catch {}
      }
      # 2) Mouse click on the Send button, verify cleared.
      if (-not $cleared) {
        $btn = Find-SendButton $root $labels
        if ($null -ne $btn) {
          $r = $btn.Current.BoundingRectangle
          [void][VaScreen.Native]::SetCursorPos(
            [int]($r.X + $r.Width / 2), [int]($r.Y + $r.Height / 2))
          Start-Sleep -Milliseconds 150
          [VaScreen.Native]::mouse_event(0x0002, 0, 0, 0, [IntPtr]::Zero)
          [VaScreen.Native]::mouse_event(0x0004, 0, 0, 0, [IntPtr]::Zero)
          $method = "click-send"
          $cleared = Wait-ComposerCleared $root $spec.text
        }
      }
      # 3) Enter inside the composer only, verify cleared.
      if (-not $cleared) {
        $comp = Find-Composer $root
        try { $comp.SetFocus(); Start-Sleep -Milliseconds 200 } catch {}
        [VaScreen.Native]::keybd_event(0x0D, 0, 0, [IntPtr]::Zero)
        [VaScreen.Native]::keybd_event(0x0D, 0, 2, [IntPtr]::Zero)
        $method = "enter"
        $cleared = Wait-ComposerCleared $root $spec.text
      }
      $result.verified_cleared = $cleared
      $result.method = $method
      # Honest: ok ONLY when the composer actually cleared.
      $result.ok = $cleared
      $result.detail = $(if ($cleared) { "sent via $method, composer cleared" }
                         else { "send not verified, text left in composer" })
    }
    "click" {
      $root = Get-UiaRoot $fg
      $r = Invoke-Element $root $spec.label
      $result.ok = [bool]$r.ok
      $result.detail = $r.detail
      if ($r.name) { $result.name = $r.name }
    }
    "scroll" {
      $delta = if ($spec.direction -eq "up") { 480 } else { -480 }
      if ($spec.amount) { $delta = [int]$spec.amount }
      [VaScreen.Native]::mouse_event(0x0800, 0, 0, $delta, [IntPtr]::Zero)
      $result.ok = $true
      $result.detail = "scrolled $($spec.direction)"
    }
    "keys" {
      if ($spec.window) {
        $target = Find-Window $spec.window
        if ($target) { [void](Focus-Window $target) }
      }
      Send-KeyCombo $spec.keys
      Start-Sleep -Milliseconds 250
      $result.focused_after = Get-FocusedInfo
      $result.ok = $true
      $result.detail = "sent keys"
    }
  }
} catch {
  $result.ok = $false
  $result.detail = $_.Exception.Message
}
$json = $result | ConvertTo-Json -Depth 6 -Compress
[System.IO.File]::WriteAllText($OutFile, $json,
  (New-Object System.Text.UTF8Encoding $false))
