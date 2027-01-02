param([switch]$Server)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class MakiWin {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, int data, UIntPtr extra);
  public const uint LEFTDOWN = 0x0002;
  public const uint LEFTUP = 0x0004;
  public const uint RIGHTDOWN = 0x0008;
  public const uint RIGHTUP = 0x0010;
  public const uint WHEEL = 0x0800;
  public const uint HWHEEL = 0x01000;
}
"@

# Enable Per-Monitor v2 DPI awareness so SetCursorPos, Cursor.Position, and
# CopyFromScreen use exact physical pixels on 125%/150%/200% Windows displays.
try {
  if (-not [MakiWin]::SetProcessDpiAwarenessContext([IntPtr](-4))) {
    [void][MakiWin]::SetProcessDPIAware()
  }
} catch {
  try { [void][MakiWin]::SetProcessDPIAware() } catch {}
}

$script:ServerMode = [bool]$Server
$script:Reply = $null

# In one-shot mode a reply prints immediately and exits. In -Server mode it
# unwinds the current action with a marker so one long-lived PowerShell process
# can handle every step without paying startup and Add-Type cost again.
function Write-Reply([hashtable]$payload) {
  if ($script:ServerMode) {
    $script:Reply = $payload
    throw "MAKI_REPLY"
  }
  $payload | ConvertTo-Json -Compress
  exit 0
}

function Get-ForegroundProcess {
  $hwnd = [MakiWin]::GetForegroundWindow()
  [uint32]$pidValue = 0
  [void][MakiWin]::GetWindowThreadProcessId($hwnd, [ref]$pidValue)
  if ($pidValue -eq 0) { return $null }
  try { return Get-Process -Id $pidValue -ErrorAction Stop } catch { return $null }
}

function Test-ForegroundTarget([string]$bundle) {
  $process = Get-ForegroundProcess
  if ($null -eq $process) { return $false }
  $name = ($process.ProcessName + ".exe").ToLowerInvariant()
  $wanted = $bundle.ToLowerInvariant()
  if ($name -eq $wanted) { return $true }
  try {
    $path = $process.MainModule.FileName
    if ($path -and ($path.ToLowerInvariant().EndsWith("\" + $wanted) -or $path.ToLowerInvariant().EndsWith("/" + $wanted))) { return $true }
  } catch {}
  return $false
}

function Require-Foreground([string]$bundle) {
  if (-not (Test-ForegroundTarget $bundle)) {
    Write-Reply @{ outcome = "changed"; detail = "target app is not foreground" }
  }
}

function Send-Keys([string]$sequence) {
  try {
    [System.Windows.Forms.SendKeys]::SendWait($sequence)
    return $true
  } catch { return $false }
}

function Escape-SendKeys([string]$text) {
  $builder = New-Object System.Text.StringBuilder
  foreach ($ch in $text.ToCharArray()) {
    if ("+^%~(){}[]".Contains([string]$ch)) {
      [void]$builder.Append("{")
      [void]$builder.Append($ch)
      [void]$builder.Append("}")
    } else {
      [void]$builder.Append($ch)
    }
  }
  return $builder.ToString()
}

function Open-Target([string]$bundle) {
  if ([string]::IsNullOrWhiteSpace($bundle)) { return $false }
  $target = $bundle.Trim()
  if ($target -match '[\x00-\x1f\x7f"]') { return $false }
  try {
    Start-Process -FilePath $target -ErrorAction Stop | Out-Null
    Start-Sleep -Milliseconds 350
    return $true
  } catch {
    # Fall back to a PATH-resolved executable without ever invoking cmd.exe
    # (cmd /c start would interpret & | ^ % in the target as shell syntax).
    try {
      $resolved = Get-Command -Name $target -ErrorAction Stop
      if ($resolved -and $resolved.Source) {
        Start-Process -FilePath $resolved.Source -ErrorAction Stop | Out-Null
        Start-Sleep -Milliseconds 350
        return $true
      }
    } catch {}
    return $false
  }
}

function Read-ForegroundText {
  try {
    Add-Type -AssemblyName UIAutomationClient -ErrorAction Stop
    Add-Type -AssemblyName UIAutomationTypes -ErrorAction Stop
    $hwnd = [MakiWin]::GetForegroundWindow()
    if ($hwnd -eq [IntPtr]::Zero) { return $null }
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
    if ($null -eq $root) { return $null }
    $scope = [System.Windows.Automation.TreeScope]::Descendants
    $parts = New-Object System.Collections.Generic.List[string]
    foreach ($want in @(
      [System.Windows.Automation.ControlType]::Text,
      [System.Windows.Automation.ControlType]::Document,
      [System.Windows.Automation.ControlType]::Edit
    )) {
      $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $want)
      $nodes = $root.FindAll($scope, $cond)
      if ($null -eq $nodes) { continue }
      $limit = [Math]::Min($nodes.Count, 400)
      for ($i = 0; $i -lt $limit; $i++) {
        $node = $nodes.Item($i)
        if ($null -eq $node) { continue }
        $name = ""
        try { $name = [string]$node.Current.Name } catch { $name = "" }
        if (-not [string]::IsNullOrWhiteSpace($name)) { [void]$parts.Add($name.Trim()) }
        try {
          $pattern = $null
          if ($node.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) {
            $value = [string]$pattern.Current.Value
            if (-not [string]::IsNullOrWhiteSpace($value)) { [void]$parts.Add($value.Trim()) }
          }
        } catch {}
        if ($parts.Count -ge 400) { break }
      }
      if ($parts.Count -ge 400) { break }
    }
    $joined = (($parts | Select-Object -Unique) -join "`n").Trim()
    if ([string]::IsNullOrWhiteSpace($joined)) { return $null }
    if ($joined.Length -gt 12000) { return $joined.Substring(0, 12000) }
    return $joined
  } catch { return $null }
}

function Move-Pointer([int]$x, [int]$y) {
  # Fast, human-looking glide: quick launch, smooth deceleration, slight arc.
  $current = [System.Windows.Forms.Cursor]::Position
  $dx = $x - $current.X
  $dy = $y - $current.Y
  $distance = [Math]::Sqrt($dx * $dx + $dy * $dy)
  if ($distance -lt 1) {
    [void][MakiWin]::SetCursorPos($x, $y)
    return
  }
  $duration = [Math]::Min(0.21, [Math]::Max(0.06, 0.05 + $distance * 0.00021))
  $frames = [Math]::Max(5, [int]($duration * 120))
  $arcSign = if (($dx * 0.6 + $dy) -ge 0) { 1 } else { -1 }
  $arc = [Math]::Min(20.0, $distance * 0.04) * $arcSign
  $nx = -$dy / $distance
  $ny = $dx / $distance
  $watch = [System.Diagnostics.Stopwatch]::StartNew()
  for ($i = 1; $i -le $frames; $i++) {
    $t = $i / $frames
    $eased = 1 - [Math]::Pow(1 - $t, 2.4)
    $bow = [Math]::Sin([Math]::PI * $t)
    $px = [int][Math]::Round($current.X + $dx * $eased + $nx * $arc * $bow)
    $py = [int][Math]::Round($current.Y + $dy * $eased + $ny * $arc * $bow)
    [void][MakiWin]::SetCursorPos($px, $py)
    $wait = [int]($duration * 1000 * $t - $watch.Elapsed.TotalMilliseconds)
    if ($wait -gt 0) { Start-Sleep -Milliseconds $wait }
  }
  [void][MakiWin]::SetCursorPos($x, $y)
}

function Get-KeySequence([string]$name) {
  if ([string]::IsNullOrWhiteSpace($name)) { return $null }
  $raw = $name.Trim().ToLowerInvariant()
  switch ($raw) {
    "cmd+l" { return "^l" }
    "cmd+a" { return "^a" }
    "cmd+f" { return "^f" }
    "cmd+t" { return "^t" }
    "cmd+w" { return "^w" }
    "cmd+c" { return "^c" }
    "cmd+v" { return "^v" }
    "cmd+x" { return "^x" }
    "cmd+z" { return "^z" }
    "cmd+r" { return "^r" }
    "cmd+s" { return "^s" }
    "cmd+n" { return "^n" }
    "return" { return "{ENTER}" }
    "enter" { return "{ENTER}" }
    "escape" { return "{ESC}" }
    "esc" { return "{ESC}" }
    "tab" { return "{TAB}" }
    "shift+tab" { return "+{TAB}" }
    "space" { return " " }
    "backspace" { return "{BACKSPACE}" }
    "delete" { return "{DELETE}" }
    "home" { return "{HOME}" }
    "end" { return "{END}" }
    "pageup" { return "{PGUP}" }
    "pagedown" { return "{PGDN}" }
    "up" { return "{UP}" }
    "down" { return "{DOWN}" }
    "left" { return "{LEFT}" }
    "right" { return "{RIGHT}" }
  }
  $parts = @($raw.Split('+') | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
  if ($parts.Count -eq 0) { return $null }
  $mods = ""
  $keyPart = $parts[$parts.Count - 1]
  for ($i = 0; $i -lt $parts.Count - 1; $i++) {
    switch ($parts[$i]) {
      "cmd" { $mods += "^" }
      "command" { $mods += "^" }
      "ctrl" { $mods += "^" }
      "control" { $mods += "^" }
      "shift" { $mods += "+" }
      "alt" { $mods += "%" }
      "option" { $mods += "%" }
      default { return $null }
    }
  }
  $mapped = switch ($keyPart) {
    "return" { "{ENTER}" }
    "enter" { "{ENTER}" }
    "escape" { "{ESC}" }
    "esc" { "{ESC}" }
    "tab" { "{TAB}" }
    "space" { " " }
    "backspace" { "{BACKSPACE}" }
    "delete" { "{DELETE}" }
    "home" { "{HOME}" }
    "end" { "{END}" }
    "pageup" { "{PGUP}" }
    "pagedown" { "{PGDN}" }
    "up" { "{UP}" }
    "down" { "{DOWN}" }
    "left" { "{LEFT}" }
    "right" { "{RIGHT}" }
    "plus" { "{+}" }
    "equal" { "=" }
    "minus" { "-" }
    default {
      if ($keyPart -match '^f([1-9]|1[0-2])$') {
        "{" + $keyPart.ToUpperInvariant() + "}"
      } elseif ($keyPart.Length -eq 1) {
        Escape-SendKeys $keyPart
      } else {
        $null
      }
    }
  }
  if ($null -eq $mapped) { return $null }
  return $mods + $mapped
}

function Batch-Move([int]$x, [int]$y, [int]$steps = 1, [int]$delayMs = 0) {
  if ($steps -le 1) {
    [void][MakiWin]::SetCursorPos($x, $y)
    if ($delayMs -gt 0) { Start-Sleep -Milliseconds $delayMs }
    return
  }
  $current = [System.Windows.Forms.Cursor]::Position
  $dx = $x - $current.X
  $dy = $y - $current.Y
  for ($i = 1; $i -le $steps; $i++) {
    $t = $i / $steps
    $px = [int][Math]::Round($current.X + $dx * $t)
    $py = [int][Math]::Round($current.Y + $dy * $t)
    [void][MakiWin]::SetCursorPos($px, $py)
    if ($delayMs -gt 0) { Start-Sleep -Milliseconds $delayMs }
  }
}

function Invoke-MouseClick([string]$button, [int]$count) {
  $down = if ($button -eq "right") { [MakiWin]::RIGHTDOWN } else { [MakiWin]::LEFTDOWN }
  $up = if ($button -eq "right") { [MakiWin]::RIGHTUP } else { [MakiWin]::LEFTUP }
  $clicks = [Math]::Max(1, [Math]::Min(2, $count))
  for ($c = 0; $c -lt $clicks; $c++) {
    [MakiWin]::mouse_event($down, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 12
    [MakiWin]::mouse_event($up, 0, 0, 0, [UIntPtr]::Zero)
    if ($c + 1 -lt $clicks) { Start-Sleep -Milliseconds 40 }
  }
}

function Save-ScreenCapture([string]$outPath, [string]$format, [int]$maxDim = 0) {
  if ([string]::IsNullOrWhiteSpace($outPath)) { return $false }
  try {
    $bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
    $bmp = New-Object System.Drawing.Bitmap($bounds.Width, $bounds.Height, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    try {
      $g = [System.Drawing.Graphics]::FromImage($bmp)
      try {
        $g.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
      } finally { $g.Dispose() }
      $target = $bmp
      $resized = $null
      if ($maxDim -gt 0 -and ([Math]::Max($bmp.Width, $bmp.Height) -gt $maxDim)) {
        $scale = $maxDim / [double][Math]::Max($bmp.Width, $bmp.Height)
        $nw = [Math]::Max(1, [int][Math]::Round($bmp.Width * $scale))
        $nh = [Math]::Max(1, [int][Math]::Round($bmp.Height * $scale))
        $resized = New-Object System.Drawing.Bitmap($nw, $nh)
        $rg = [System.Drawing.Graphics]::FromImage($resized)
        try {
          $rg.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
          $rg.DrawImage($bmp, 0, 0, $nw, $nh)
        } finally { $rg.Dispose() }
        $target = $resized
      }
      try {
        if ($format -eq "jpeg") {
          $target.Save($outPath, [System.Drawing.Imaging.ImageFormat]::Jpeg)
        } else {
          $target.Save($outPath, [System.Drawing.Imaging.ImageFormat]::Bmp)
        }
      } finally {
        if ($null -ne $resized) { $resized.Dispose() }
      }
    } finally { $bmp.Dispose() }
    return (Test-Path -LiteralPath $outPath)
  } catch { return $false }
}

function Invoke-MakiAction($request) {
  $script:Reply = $null
  $action = [string]$request.action
  $bundle = [string]$request.bundle
  try {
    switch ($action) {
      "open" {
        if (Open-Target $bundle) { Write-Reply @{ outcome = "ok" } }
        Write-Reply @{ outcome = "unavailable"; detail = "app unavailable" }
      }
      "navigate" {
        $address = ([string]$request.url).Trim()
        $uri = $null
        if ($address -match '[\x00-\x1f\x7f"]' -or $address.Length -gt 2048 -or
            -not [System.Uri]::TryCreate($address, [System.UriKind]::Absolute, [ref]$uri) -or
            ($uri.Scheme -ne "http" -and $uri.Scheme -ne "https") -or
            [string]::IsNullOrWhiteSpace($uri.Host)) {
          Write-Reply @{ outcome = "unavailable"; detail = "bad url" }
        }
        try {
          Start-Process -FilePath $uri.AbsoluteUri -ErrorAction Stop | Out-Null
          Start-Sleep -Milliseconds 400
          Write-Reply @{ outcome = "ok" }
        } catch {
          Write-Reply @{ outcome = "unavailable"; detail = "url failed" }
        }
      }
      "key" {
        Require-Foreground $bundle
        $sequence = Get-KeySequence ([string]$request.key)
        if ($null -eq $sequence) { Write-Reply @{ outcome = "unavailable"; detail = "unknown key" } }
        if (Send-Keys $sequence) { Write-Reply @{ outcome = "ok" } }
        Write-Reply @{ outcome = "unavailable"; detail = "key failed" }
      }
      "type" {
        Require-Foreground $bundle
        $text = [string]$request.text
        if ([string]::IsNullOrEmpty($text) -or $text.Length -gt 4000) { Write-Reply @{ outcome = "unavailable"; detail = "bad text" } }
        if (Send-Keys (Escape-SendKeys $text)) { Write-Reply @{ outcome = "ok" } }
        Write-Reply @{ outcome = "unavailable"; detail = "typing failed" }
      }
      "move" {
        Require-Foreground $bundle
        $x = [int]$request.x
        $y = [int]$request.y
        Move-Pointer $x $y
        Write-Reply @{ outcome = "ok" }
      }
      "click" {
        Require-Foreground $bundle
        $x = [int]$request.x
        $y = [int]$request.y
        Move-Pointer $x $y
        if (-not (Test-ForegroundTarget $bundle)) { Write-Reply @{ outcome = "changed"; detail = "focus moved" } }
        [MakiWin]::mouse_event([MakiWin]::LEFTDOWN, 0, 0, 0, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 20
        [MakiWin]::mouse_event([MakiWin]::LEFTUP, 0, 0, 0, [UIntPtr]::Zero)
        Write-Reply @{ outcome = "ok" }
      }
      "scroll" {
        Require-Foreground $bundle
        $lines = [int]$request.lines
        if ($lines -eq 0) { Write-Reply @{ outcome = "unavailable"; detail = "bad scroll" } }
        [MakiWin]::mouse_event([MakiWin]::WHEEL, 0, 0, ($lines * 120), [UIntPtr]::Zero)
        Write-Reply @{ outcome = "ok" }
      }
      "read" {
        Require-Foreground $bundle
        $wait = [int]$request.waitMs
        if ($wait -gt 0) { Start-Sleep -Milliseconds ([Math]::Min($wait, 2500)) }
        $text = Read-ForegroundText
        if ($null -eq $text) { Write-Reply @{ outcome = "unavailable"; detail = "No readable window text" } }
        Write-Reply @{ outcome = "ok"; observation = $text }
      }
      "frontmost" {
        $proc = Get-ForegroundProcess
        if ($null -eq $proc) { Write-Reply @{ outcome = "unavailable"; detail = "no foreground window" } }
        $name = [string]$proc.ProcessName
        $bundleId = $name + ".exe"
        Write-Reply @{ outcome = "ok"; name = $name; bundle_id = $bundleId }
      }
      "global_move" {
        Move-Pointer ([int][Math]::Round([double]$request.x)) ([int][Math]::Round([double]$request.y))
        Write-Reply @{ outcome = "ok" }
      }
      "global_click" {
        if ($null -ne $request.x -and $null -ne $request.y) {
          Move-Pointer ([int][Math]::Round([double]$request.x)) ([int][Math]::Round([double]$request.y))
        }
        $btn = if ($request.button) { ([string]$request.button).ToLowerInvariant() } else { "left" }
        $cnt = if ($request.count) { [int]$request.count } else { 1 }
        Invoke-MouseClick $btn $cnt
        Write-Reply @{ outcome = "ok" }
      }
      "global_type" {
        $text = [string]$request.text
        if ([string]::IsNullOrEmpty($text) -or $text.Length -gt 4000) { Write-Reply @{ outcome = "unavailable"; detail = "bad text" } }
        if (Send-Keys (Escape-SendKeys $text)) { Write-Reply @{ outcome = "ok" } }
        Write-Reply @{ outcome = "unavailable"; detail = "typing failed" }
      }
      "global_key" {
        $chord = if ($request.chord) { [string]$request.chord } else { [string]$request.key }
        $sequence = Get-KeySequence $chord
        if ($null -eq $sequence) { Write-Reply @{ outcome = "unavailable"; detail = "unknown key" } }
        if (Send-Keys $sequence) { Write-Reply @{ outcome = "ok" } }
        Write-Reply @{ outcome = "unavailable"; detail = "key failed" }
      }
      "global_scroll" {
        $dy = if ($null -ne $request.dy) { [int]$request.dy } else { 0 }
        $dx = if ($null -ne $request.dx) { [int]$request.dx } else { 0 }
        if ($dy -eq 0 -and $dx -eq 0) { Write-Reply @{ outcome = "unavailable"; detail = "bad scroll" } }
        if ($dy -ne 0) { [MakiWin]::mouse_event([MakiWin]::WHEEL, 0, 0, ($dy * 120), [UIntPtr]::Zero) }
        if ($dx -ne 0) { [MakiWin]::mouse_event([MakiWin]::HWHEEL, 0, 0, ($dx * 120), [UIntPtr]::Zero) }
        Write-Reply @{ outcome = "ok" }
      }
      "capture_bmp" {
        $outPath = [string]$request.path
        if (Save-ScreenCapture $outPath "bmp" 0) { Write-Reply @{ outcome = "ok" } }
        Write-Reply @{ outcome = "unavailable"; detail = "screen capture failed" }
      }
      "capture_jpeg" {
        $outPath = [string]$request.path
        $maxDim = if ($request.maxDim) { [int]$request.maxDim } else { 1600 }
        if (Save-ScreenCapture $outPath "jpeg" $maxDim) { Write-Reply @{ outcome = "ok" } }
        Write-Reply @{ outcome = "unavailable"; detail = "screen capture failed" }
      }
      "paint_batch" {
        $rawItems = if ($null -ne $request.actions) { $request.actions } else { $request.ops }
        if ($null -eq $rawItems) { Write-Reply @{ outcome = "unavailable"; detail = "missing actions" } }
        $items = @($rawItems)
        $watch = [System.Diagnostics.Stopwatch]::StartNew()
        $done = 0
        foreach ($op in $items) {
          $kind = if ($op.kind) { [string]$op.kind } else { [string]$op.op }
          switch ($kind) {
            "click" {
              Batch-Move ([int][Math]::Round([double]$op.x)) ([int][Math]::Round([double]$op.y)) 1 1
              Invoke-MouseClick "left" 1
              $done++
            }
            "drag" {
              $pts = @($op.points)
              if ($pts.Count -ge 2) {
                $getXY = {
                  param($p)
                  if ($p -is [System.Array] -or $p -is [System.Collections.IList]) {
                    return @([int][Math]::Round([double]$p[0]), [int][Math]::Round([double]$p[1]))
                  }
                  return @([int][Math]::Round([double]$p.x), [int][Math]::Round([double]$p.y))
                }
                $first = & $getXY $pts[0]
                Batch-Move $first[0] $first[1] 1 1
                [MakiWin]::mouse_event([MakiWin]::LEFTDOWN, 0, 0, 0, [UIntPtr]::Zero)
                Start-Sleep -Milliseconds 3
                for ($pi = 1; $pi -lt $pts.Count; $pi++) {
                  $xy = & $getXY $pts[$pi]
                  Batch-Move $xy[0] $xy[1] 2 1
                }
                $last = & $getXY $pts[$pts.Count - 1]
                [void][MakiWin]::SetCursorPos($last[0], $last[1])
                [MakiWin]::mouse_event([MakiWin]::LEFTUP, 0, 0, 0, [UIntPtr]::Zero)
                Start-Sleep -Milliseconds 1
                [MakiWin]::mouse_event([MakiWin]::LEFTUP, 0, 0, 0, [UIntPtr]::Zero)
                $done++
              }
            }
            "sleep" {
              $ms = [Math]::Max(0, [Math]::Min(1000, [int]$op.ms))
              if ($ms -gt 0) { Start-Sleep -Milliseconds $ms }
            }
          }
        }
        $watch.Stop()
        $elapsedMs = [int][Math]::Round($watch.Elapsed.TotalMilliseconds)
        Write-Reply @{ outcome = "ok"; count = $done; actions = $done; elapsedMs = $elapsedMs }
      }
      "press_control" {
        Write-Reply @{ outcome = "unavailable"; detail = "Use a desktop sequence on Windows" }
      }
      default {
        Write-Reply @{ outcome = "unavailable"; detail = "unknown action" }
      }
    }
    if ($null -eq $script:Reply) {
      Write-Reply @{ outcome = "unavailable"; detail = "no reply" }
    }
  } catch {
    if ($_.Exception.Message -ne "MAKI_REPLY") {
      $script:Reply = @{ outcome = "unknown"; detail = [string]$_.Exception.Message }
    }
  }
  $out = $script:Reply
  $script:Reply = $null
  return $out
}

if ($script:ServerMode) {
  # Persistent mode: one JSON request per line in, one JSON reply per line out.
  while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    $parsed = $null
    try { $parsed = $line | ConvertFrom-Json } catch { $parsed = $null }
    if ($null -eq $parsed) {
      $response = @{ outcome = "unavailable"; detail = "bad request" }
    } else {
      $response = Invoke-MakiAction $parsed
    }
    if ($null -eq $response) { $response = @{ outcome = "unavailable"; detail = "no reply" } }
    [Console]::Out.WriteLine(($response | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
  }
  exit 0
}

$raw = [Console]::In.ReadToEnd()
try {
  $request = $raw | ConvertFrom-Json
} catch {
  @{ outcome = "unavailable"; detail = "bad request" } | ConvertTo-Json -Compress
  exit 0
}
$response = Invoke-MakiAction $request
if ($null -eq $response) { $response = @{ outcome = "unavailable"; detail = "no reply" } }
$response | ConvertTo-Json -Compress
