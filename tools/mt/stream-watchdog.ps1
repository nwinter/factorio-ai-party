# (mt309 cp27b, note-mt309-z28/z29) OBS stops when chonk is silent. public_stream's supervisor on chonk touches
# $root\chonk-heartbeat.txt every 60 s. This watchdog runs on pogwin as a scheduled task with no trigger (on demand
# only: never at logon or boot), one instance at a time, so it outlives the ssh session that starts it. Every 30 s
# it reads the heartbeat's age from the file's LastWriteTime by pogwin's own clock. Past -SilenceSec (900 s), it
# stops OBS's stream and recording through obs-websocket on pogwin's own 127.0.0.1, writes watchdog-fired.json,
# and exits. It never completes the YouTube broadcast, stops the camera or restarts OBS: chonk's section D does.
#   stream-watchdog.ps1 -Action start|stop|status|check [-SilenceSec 900] [-Version 2.1.24]
#   check: connects to OBS (GetVersion) and prints whether it streams and records; changes nothing.
param([ValidateSet('start','stop','status','check','run')][string]$Action = 'status',
      [ValidateRange(60, 86400)][int]$SilenceSec = 900,
      [ValidateSet('2.0.77','2.1.24')][string]$Version = '2.0.77')
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = if ($Version -eq '2.1.24') { 'D:\pog\mt-stream21' } else { 'D:\pog\mt-stream' }
$task = if ($Version -eq '2.1.24') { 'pog-mt-stream21-watchdog' } else { 'pog-mt-stream-watchdog' }
$beat = "$root\chonk-heartbeat.txt"
$log = "$root\watchdog.log"
$fired = "$root\watchdog-fired.json"

function Log([string]$text) {
  Add-Content -LiteralPath $log -Value ("{0} {1}" -f [DateTimeOffset]::UtcNow.ToString('o'), $text)
}

function Obs-Call([string[]]$requests) {
  # obs-websocket 5: Hello (op 0), Identify (op 1), Identified (op 2), Request (op 6), RequestResponse (op 7).
  $cfg = Get-Content -LiteralPath "$env:APPDATA\obs-studio\plugin_config\obs-websocket\config.json" -Raw | ConvertFrom-Json
  $ws = New-Object System.Net.WebSockets.ClientWebSocket
  $ct = [System.Threading.CancellationToken]::None
  $ws.ConnectAsync([Uri]"ws://127.0.0.1:$($cfg.server_port)", $ct).Wait(10000) | Out-Null
  if ($ws.State -ne 'Open') { throw 'obs-websocket did not open' }
  $buf = New-Object byte[] 65536
  function Recv {
    $text = ''
    do {
      $t = $ws.ReceiveAsync([ArraySegment[byte]]$buf, $ct)
      if (-not $t.Wait(10000)) { throw 'obs-websocket read timed out' }
      $text += [Text.Encoding]::UTF8.GetString($buf, 0, $t.Result.Count)
    } until ($t.Result.EndOfMessage)
    $text | ConvertFrom-Json
  }
  function Send($obj) {
    $bytes = [Text.Encoding]::UTF8.GetBytes(($obj | ConvertTo-Json -Compress -Depth 6))
    $ws.SendAsync([ArraySegment[byte]]$bytes, 'Text', $true, $ct).Wait(10000) | Out-Null
  }
  try {
    $hello = Recv
    $ident = @{op = 1; d = @{rpcVersion = 1}}
    if ($hello.d.authentication) {
      $sha = [Security.Cryptography.SHA256]::Create()
      $secret = [Convert]::ToBase64String($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($cfg.server_password + $hello.d.authentication.salt)))
      $ident.d.authentication = [Convert]::ToBase64String($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($secret + $hello.d.authentication.challenge)))
    }
    Send $ident
    if ((Recv).op -ne 2) { throw 'obs-websocket identify failed' }
    $out = @{}
    foreach ($r in $requests) {
      Send @{op = 6; d = @{requestType = $r; requestId = $r}}
      do { $m = Recv } until ($m.op -eq 7 -and $m.d.requestId -eq $r)
      $out[$r] = $m.d
    }
    $out
  } finally {
    $ws.Dispose()
  }
}

function Remove-Watchdog {
  # the task, then any instance of this script's run loop still alive (its own command line, by PID)
  if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $task
    Unregister-ScheduledTask -TaskName $task -Confirm:$false
  }
  Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object {
    $_.CommandLine -and $_.CommandLine.Contains("$root\stream-watchdog.ps1") -and $_.CommandLine.Contains('-Action run')
  } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
}

function Outputs {
  $s = Obs-Call @('GetStreamStatus', 'GetRecordStatus')
  @{streaming = [bool]$s.GetStreamStatus.responseData.outputActive; recording = [bool]$s.GetRecordStatus.responseData.outputActive}
}

if ($Action -eq 'check') {
  Outputs | ConvertTo-Json -Compress
  exit
}
if ($Action -eq 'status') {
  $t = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
  $age = if (Test-Path -LiteralPath $beat) { [int]((Get-Date).ToUniversalTime() - (Get-Item -LiteralPath $beat).LastWriteTimeUtc).TotalSeconds } else { $null }
  $runs = @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object {
    $_.CommandLine -and $_.CommandLine.Contains("$root\stream-watchdog.ps1") -and $_.CommandLine.Contains('-Action run') }).Count
  $triggers = if ($t) { @($t.Triggers | Where-Object { $_ }).Count } else { 0 }   # @($null).Count is 1
  @{task = if ($t) { [string]$t.State } else { $null }; triggers = $triggers; instances = $runs; heartbeat_age = $age;
    fired = (Test-Path -LiteralPath $fired)} | ConvertTo-Json -Compress
  exit
}
if ($Action -eq 'stop') {
  Remove-Watchdog
  Log 'stopped by chonk'
  exit
}
if ($Action -eq 'start') {
  Outputs | Out-Null   # fails here, at chonk's start, when the watchdog could not reach OBS later
  Remove-Watchdog      # one instance at a time
  New-Item -ItemType Directory -Force $root | Out-Null
  Set-Content -LiteralPath $beat -Value start
  Remove-Item -LiteralPath $fired -ErrorAction SilentlyContinue
  $self = "$root\stream-watchdog.ps1"
  $spec = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$self`" -Action run -SilenceSec $SilenceSec -Version $Version"
  $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive
  $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
  Register-ScheduledTask -TaskName $task -Action $spec -Principal $principal -Settings $settings -Force | Out-Null
  Start-ScheduledTask -TaskName $task
  for ($i = 0; $i -lt 20; $i++) {
    if ((Get-ScheduledTask -TaskName $task).State -eq 'Running') { Write-Output "watchdog running, silence $SilenceSec s"; exit }
    Start-Sleep -Seconds 1
  }
  throw 'watchdog task did not start'
}
# run
Log "watching $beat, silence $SilenceSec s"
while ($true) {
  Start-Sleep -Seconds 30
  if (-not (Test-Path -LiteralPath $beat)) { continue }
  $age = ((Get-Date).ToUniversalTime() - (Get-Item -LiteralPath $beat).LastWriteTimeUtc).TotalSeconds
  if ($age -lt $SilenceSec) { continue }
  try {
    $o = Outputs
    $stopped = @()
    if ($o.streaming) { Obs-Call @('StopStream') | Out-Null; $stopped += 'stream' }
    if ($o.recording) { Obs-Call @('StopRecord') | Out-Null; $stopped += 'recording' }
    $row = @{at = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds(); heartbeat_age = [int]$age; silence = $SilenceSec; stopped = $stopped}
    Set-Content -LiteralPath $fired -Value ($row | ConvertTo-Json -Compress)
    Log ("chonk silent {0} s: stopped {1}" -f [int]$age, ($(if ($stopped.Count) { $stopped -join ', ' } else { 'nothing (OBS idle)' })))
    exit
  } catch {
    Log ("chonk silent {0} s; OBS stop failed, retrying: {1}" -f [int]$age, $_.Exception.Message)
  }
}
