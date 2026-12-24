param()
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$raw = [Console]::In.ReadToEnd()
try {
  $request = $raw | ConvertFrom-Json
  $action = [string]$request.action
  $bundle = [string]$request.bundle
} catch {
  @{ outcome = "unavailable"; detail = "bad request" } | ConvertTo-Json -Compress
  exit 0
}

function Write-Reply([hashtable]$payload) {
  $payload | ConvertTo-Json -Compress
  exit 0
}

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
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, int data, UIntPtr extra);
  public const uint LEFTDOWN = 0x0002;
  public const uint LEFTUP = 0x0004;
  public const uint WHEEL = 0x0800;
}
"@

function Get-ForegroundProcess {
  $hwnd = [MakiWin]::GetForegroundWindow()
  [uint32]$pidValue = 0
  [void][MakiWin]::GetWindowThreadProcessId($hwnd, [ref]$pidValue)
  if ($pidValue -eq 0) { return $null }
  try { return Get-Process -Id $pidValue -ErrorAction Stop } catch { return $null }
}

function Test-ForegroundTarget {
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

function Require-Foreground {
  if (-not (Test-ForegroundTarget)) {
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

function Open-Target {
  if ([string]::IsNullOrWhiteSpace($bundle)) { return $false }
  try {
    Start-Process -FilePath $bundle | Out-Null
    Start-Sleep -Milliseconds 350
    return $true
  } catch {
    try {
      Start-Process -FilePath "cmd.exe" -ArgumentList @("/c", "start", "", $bundle) -WindowStyle Hidden | Out-Null
      Start-Sleep -Milliseconds 450
      return $true
    } catch { return $false }
  }
}

function Move-Pointer([int]$x, [int]$y) {
  $point = New-Object System.Drawing.Point([int]$x, [int]$y)
  $current = [System.Windows.Forms.Cursor]::Position
  $steps = 12
  for ($i = 1; $i -le $steps; $i++) {
    $t = 1 - [Math]::Pow(1 - ($i / $steps), 3)
    $nx = [int]($current.X + ($x - $current.X) * $t)
    $ny = [int]($current.Y + ($y - $current.Y) * $t)
    [void][MakiWin]::SetCursorPos($nx, $ny)
    Start-Sleep -Milliseconds 7
  }
  [void][MakiWin]::SetCursorPos($point.X, $point.Y)
}

function Get-KeySequence([string]$name) {
  switch ($name) {
    "cmd+l" { return "^l" }
    "cmd+a" { return "^a" }
    "cmd+f" { return "^f" }
    "cmd+t" { return "^t" }
    "cmd+w" { return "^w" }
    "return" { return "{ENTER}" }
    "escape" { return "{ESC}" }
    "tab" { return "{TAB}" }
    "shift+tab" { return "+{TAB}" }
    "space" { return " " }
    "backspace" { return "{BACKSPACE}" }
    "up" { return "{UP}" }
    "down" { return "{DOWN}" }
    "left" { return "{LEFT}" }
    "right" { return "{RIGHT}" }
    default { return $null }
  }
}

switch ($action) {
  "open" {
    if (Open-Target) { Write-Reply @{ outcome = "ok" } }
    Write-Reply @{ outcome = "unavailable"; detail = "app unavailable" }
  }
  "navigate" {
    $address = [string]$request.url
    if ($address -notmatch '^https?://') { Write-Reply @{ outcome = "unavailable"; detail = "bad url" } }
    try {
      Start-Process $address | Out-Null
      Start-Sleep -Milliseconds 400
      Write-Reply @{ outcome = "ok" }
    } catch {
      Write-Reply @{ outcome = "unavailable"; detail = "url failed" }
    }
  }
  "key" {
    Require-Foreground
    $sequence = Get-KeySequence ([string]$request.key)
    if ($null -eq $sequence) { Write-Reply @{ outcome = "unavailable"; detail = "unknown key" } }
    if (Send-Keys $sequence) { Write-Reply @{ outcome = "ok" } }
    Write-Reply @{ outcome = "unavailable"; detail = "key failed" }
  }
  "type" {
    Require-Foreground
    $text = [string]$request.text
    if ([string]::IsNullOrEmpty($text) -or $text.Length -gt 4000) { Write-Reply @{ outcome = "unavailable"; detail = "bad text" } }
    if (Send-Keys (Escape-SendKeys $text)) { Write-Reply @{ outcome = "ok" } }
    Write-Reply @{ outcome = "unavailable"; detail = "typing failed" }
  }
  "move" {
    Require-Foreground
    $x = [int]$request.x
    $y = [int]$request.y
    Move-Pointer $x $y
    Write-Reply @{ outcome = "ok" }
  }
  "click" {
    Require-Foreground
    $x = [int]$request.x
    $y = [int]$request.y
    Move-Pointer $x $y
    if (-not (Test-ForegroundTarget)) { Write-Reply @{ outcome = "changed"; detail = "focus moved" } }
    [MakiWin]::mouse_event([MakiWin]::LEFTDOWN, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 20
    [MakiWin]::mouse_event([MakiWin]::LEFTUP, 0, 0, 0, [UIntPtr]::Zero)
    Write-Reply @{ outcome = "ok" }
  }
  "scroll" {
    Require-Foreground
    $lines = [int]$request.lines
    if ($lines -eq 0) { Write-Reply @{ outcome = "unavailable"; detail = "bad scroll" } }
    [MakiWin]::mouse_event([MakiWin]::WHEEL, 0, 0, ($lines * 120), [UIntPtr]::Zero)
    Write-Reply @{ outcome = "ok" }
  }
  "read" {
    Require-Foreground
    $wait = [int]$request.waitMs
    if ($wait -gt 0) { Start-Sleep -Milliseconds ([Math]::Min($wait, 2500)) }
    Write-Reply @{ outcome = "ok" }
  }
  "press_control" {
    Write-Reply @{ outcome = "unavailable"; detail = "Use a desktop sequence on Windows" }
  }
  default {
    Write-Reply @{ outcome = "unavailable"; detail = "unknown action" }
  }
}
