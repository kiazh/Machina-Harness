param(
  [Parameter(Mandatory = $true)][string]$Out,
  [Parameter(Mandatory = $true)][string]$Stop,
  [int]$MaxSeconds = 30,
  [double]$SilenceSeconds = 1.5
)
$ErrorActionPreference = "Stop"
$script:Transcript = ""
$script:LastSpeech = $null
$script:Started = Get-Date
$utf8 = New-Object System.Text.UTF8Encoding($false)

function Write-VoiceState([string]$State, [string]$Message = "", [string]$Permission = "") {
  $payload = @{ state = $State; transcript = $script:Transcript }
  if ($Message) { $payload.error = $Message }
  if ($Permission) { $payload.permission = $Permission }
  $json = $payload | ConvertTo-Json -Compress
  $tmp = "$Out.tmp"
  [System.IO.File]::WriteAllText($tmp, $json, $utf8)
  if (Test-Path -LiteralPath $Out) { Remove-Item -LiteralPath $Out -Force }
  Move-Item -LiteralPath $tmp -Destination $Out -Force
}

try {
  try { [System.IO.File]::WriteAllText("$Out.pid", "$PID", $utf8) } catch {}
  Write-VoiceState "starting"
  Add-Type -AssemblyName System.Speech
  $culture = [System.Globalization.CultureInfo]::CurrentUICulture
  $recognizer = New-Object System.Speech.Recognition.SpeechRecognitionEngine($culture)
  $recognizer.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
  $recognizer.SetInputToDefaultAudioDevice()
  $handler = [System.EventHandler[System.Speech.Recognition.SpeechRecognizedEventArgs]] {
    param($sender, $eventArgs)
    $text = $eventArgs.Result.Text
    if ($text) {
      $script:Transcript = $text.Trim()
      $script:LastSpeech = Get-Date
      Write-VoiceState "listening"
    }
  }
  $recognizer.add_SpeechRecognized($handler)
  Write-VoiceState "listening"
  $recognizer.RecognizeAsync([System.Speech.Recognition.RecognizeMode]::Multiple)
  while ($true) {
    Start-Sleep -Milliseconds 140
    if (Test-Path -LiteralPath $Stop) {
      try { Remove-Item -LiteralPath $Stop -Force } catch {}
      break
    }
    $now = Get-Date
    if (($now - $script:Started).TotalSeconds -ge $MaxSeconds) { break }
    if ($null -ne $script:LastSpeech) {
      if (($now - $script:LastSpeech).TotalSeconds -ge $SilenceSeconds) { break }
    } elseif (($now - $script:Started).TotalSeconds -ge 10) {
      break
    }
  }
  Write-VoiceState "finishing"
  try { $recognizer.RecognizeAsyncStop() } catch {}
  Start-Sleep -Milliseconds 700
  Write-VoiceState "done"
  exit 0
} catch {
  try {
    Write-VoiceState "error" ("Voice input failed: " + $_.Exception.Message)
  } catch {}
  exit 0
}
