param(
  [string]$Out = "",
  [string]$Stop = "",
  [int]$MaxSeconds = 30,
  [double]$SilenceSeconds = 1.1,
  [switch]$Continuous,
  [switch]$CheckPermissions
)
$ErrorActionPreference = "Stop"

if ($CheckPermissions) {
  $mic = "authorized"
  try {
    foreach ($key in @(
      "HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone",
      "HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone\NonPackaged"
    )) {
      if (Test-Path $key) {
        $val = (Get-ItemProperty -Path $key -Name "Value" -ErrorAction SilentlyContinue).Value
        if ($val -eq "Deny") { $mic = "denied"; break }
      }
    }
  } catch {}
  $speech = "authorized"
  try {
    Add-Type -AssemblyName System.Speech
    $installed = @([System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers())
    if ($installed.Count -eq 0) { $speech = "unavailable" }
  } catch {
    $speech = "unavailable"
  }
  (@{ microphone = $mic; speech = $speech } | ConvertTo-Json -Compress)
  exit 0
}

if ([string]::IsNullOrWhiteSpace($Out) -or [string]::IsNullOrWhiteSpace($Stop)) {
  exit 2
}
$script:ContinuousMode = [bool]$Continuous
$script:Transcript = ""
$script:FinalParts = New-Object System.Collections.Generic.List[string]
$script:LastUtterance = ""
$script:UtteranceSeq = 0
$script:LastSpeech = $null
$script:Started = Get-Date
$utf8 = New-Object System.Text.UTF8Encoding($false)

function Write-VoiceState([string]$State, [string]$Message = "", [string]$Permission = "") {
  $payload = @{
    state = $State
    continuous = $script:ContinuousMode
    transcript = $script:Transcript
    utteranceSeq = $script:UtteranceSeq
  }
  if (-not [string]::IsNullOrWhiteSpace($script:LastUtterance)) {
    $payload.utterance = $script:LastUtterance
  }
  if ($Message) { $payload.error = $Message }
  if ($Permission) { $payload.permission = $Permission }
  $json = $payload | ConvertTo-Json -Compress
  $tmp = "$Out.tmp"
  [System.IO.File]::WriteAllText($tmp, $json, $utf8)
  if (Test-Path -LiteralPath $Out) { Remove-Item -LiteralPath $Out -Force }
  Move-Item -LiteralPath $tmp -Destination $Out -Force
}

function Commit-ContinuousUtterance {
  $committed = $script:Transcript.Trim()
  $script:FinalParts.Clear()
  $script:Transcript = ""
  $script:LastSpeech = $null
  if (-not [string]::IsNullOrWhiteSpace($committed)) {
    $script:UtteranceSeq++
    $script:LastUtterance = $committed
  }
  Write-VoiceState "listening"
}

try {
  try { [System.IO.File]::WriteAllText("$Out.pid", "$PID", $utf8) } catch {}
  Write-VoiceState "starting"
  Add-Type -AssemblyName System.Speech
  $culture = [System.Globalization.CultureInfo]::CurrentUICulture
  $recognizer = New-Object System.Speech.Recognition.SpeechRecognitionEngine($culture)
  $recognizer.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
  $recognizer.SetInputToDefaultAudioDevice()

  $hypHandler = [System.EventHandler[System.Speech.Recognition.SpeechHypothesizedEventArgs]] {
    param($sender, $eventArgs)
    $partial = [string]$eventArgs.Result.Text
    if (-not [string]::IsNullOrWhiteSpace($partial)) {
      $prefix = ($script:FinalParts -join " ").Trim()
      $script:Transcript = if ($prefix) { "$prefix $($partial.Trim())" } else { $partial.Trim() }
      $script:LastSpeech = Get-Date
      Write-VoiceState "listening"
    }
  }
  $recHandler = [System.EventHandler[System.Speech.Recognition.SpeechRecognizedEventArgs]] {
    param($sender, $eventArgs)
    $text = [string]$eventArgs.Result.Text
    if (-not [string]::IsNullOrWhiteSpace($text)) {
      [void]$script:FinalParts.Add($text.Trim())
      $script:Transcript = ($script:FinalParts -join " ").Trim()
      $script:LastSpeech = Get-Date
      Write-VoiceState "listening"
    }
  }
  $recognizer.add_SpeechHypothesized($hypHandler)
  $recognizer.add_SpeechRecognized($recHandler)
  Write-VoiceState "listening"
  $recognizer.RecognizeAsync([System.Speech.Recognition.RecognizeMode]::Multiple)
  while ($true) {
    Start-Sleep -Milliseconds 100
    if (Test-Path -LiteralPath $Stop) {
      try { Remove-Item -LiteralPath $Stop -Force } catch {}
      break
    }
    $now = Get-Date
    if ($script:ContinuousMode) {
      if ($null -ne $script:LastSpeech -and -not [string]::IsNullOrWhiteSpace($script:Transcript)) {
        if (($now - $script:LastSpeech).TotalSeconds -ge $SilenceSeconds) {
          Commit-ContinuousUtterance
        }
      }
      continue
    }
    if (($now - $script:Started).TotalSeconds -ge $MaxSeconds) { break }
    if ($null -ne $script:LastSpeech) {
      if (($now - $script:LastSpeech).TotalSeconds -ge $SilenceSeconds) { break }
    } elseif (($now - $script:Started).TotalSeconds -ge 10) {
      break
    }
  }
  Write-VoiceState "finishing"
  try { $recognizer.RecognizeAsyncStop() } catch {}
  Start-Sleep -Milliseconds (if ($script:ContinuousMode) { 300 } else { 650 })
  Write-VoiceState "done"
  exit 0
} catch {
  try {
    Write-VoiceState "error" ("Voice input failed: " + $_.Exception.Message)
  } catch {}
  exit 0
}
