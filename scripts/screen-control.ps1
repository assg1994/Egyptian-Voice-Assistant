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
  foreach ($try in 1..3) {
    # Alt-key trick: Windows lets a process that just sent input
    # bring another window to the foreground.
    [VaScreen.Native]::keybd_event(0x12, 0, 0, [IntPtr]::Zero)
    [VaScreen.Native]::keybd_event(0x12, 0, 2, [IntPtr]::Zero)
    # Alt alone activates the menu bar; Esc leaves menu mode.
    [VaScreen.Native]::keybd_event(0x1B, 0, 0, [IntPtr]::Zero)
    [VaScreen.Native]::keybd_event(0x1B, 0, 2, [IntPtr]::Zero)
    [void][VaScreen.Native]::ShowWindow([IntPtr]$w.hwnd, 9)
    [void][VaScreen.Native]::SetForegroundWindow([IntPtr]$w.hwnd)
    Start-Sleep -Milliseconds 450
    if ([VaScreen.Native]::GetForegroundWindow().ToInt64() -eq $w.hwnd) {
      return $true
    }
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
      # Put keyboard focus into the editable element itself (menu bars
      # and toolbars otherwise steal it after a window focus change).
      try {
        $root = Get-UiaRoot ([VaScreen.Native]::GetForegroundWindow())
        foreach ($ct in @([System.Windows.Automation.ControlType]::Edit,
                          [System.Windows.Automation.ControlType]::Document)) {
          $cond = New-Object System.Windows.Automation.PropertyCondition(
            $script:AE::ControlTypeProperty, $ct)
          $edit = $root.FindFirst(
            [System.Windows.Automation.TreeScope]::Descendants, $cond)
          if ($null -ne $edit -and $edit.Current.IsKeyboardFocusable) {
            $edit.SetFocus(); Start-Sleep -Milliseconds 200; break
          }
        }
      } catch {}
      $focused = Get-FocusedInfo
      $result.focused_before = $focused
      $editableTypes = @("Edit", "Document", "ComboBox", "Text")
      if ($focused -and $focused.type -notin $editableTypes -and
          -not $spec.force) {
        $result.detail = "focused control is not editable: $($focused.type) $($focused.name)"
        break
      }
      $oldClip = $null
      try { $oldClip = Get-Clipboard -Raw } catch {}
      Set-Clipboard -Value $spec.text
      Start-Sleep -Milliseconds 120
      Send-KeyCombo "^v"
      Start-Sleep -Milliseconds 350
      $after = Get-FocusedInfo
      $result.focused_after = $after
      $result.verified = [bool]($after -and $after.value -and
        $after.value.Contains($spec.text))
      if ($null -ne $oldClip) {
        Start-Sleep -Milliseconds 150
        try { Set-Clipboard -Value $oldClip } catch {}
        $result.clipboard_restored = $true
      }
      $result.ok = $true
      $result.detail = "pasted via clipboard"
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
      }
      $root = Get-UiaRoot ([VaScreen.Native]::GetForegroundWindow())
      $sent = $false
      foreach ($label in @($spec.send_labels)) {
        $r = Invoke-Element $root $label
        if ($r.ok) {
          $result.detail = $r.detail; $sent = $true; break
        }
      }
      if (-not $sent) {
        [System.Windows.Forms.SendKeys]::SendWait("{ENTER}")
        $result.detail = "pressed Enter"
      }
      Start-Sleep -Milliseconds 300
      $result.ok = $true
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
