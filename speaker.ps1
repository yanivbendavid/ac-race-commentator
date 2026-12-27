# Race Commentator voice helper.
# Reads one JSON object per line on stdin: {"text": "...", "ctx": "...", "prio": n}
# Turns it into speech with Kokoro, Piper or the Windows voice, and plays it.
# - AI mode (-Ai): asks Claude to write the line first; falls back to "text".
# - Pipelined: while one line plays, the next is already being generated.
# - Runs at below-normal priority so the game keeps the CPU.
# - A line {"clip": "x.wav"} plays a ready-made sound file, also while the voice is still loading.
# - A line with "parts" plays recordings from qwen\library and qwen\names joined together.
# - A line {"record": "x.wav", "text": "..."} records a driver's name for later, without playing it.
# When a line STARTS playing it writes "<count><TAB><spoken text>" to StateFile,
# which tells the app it can send the next line.
param(
    [string]$StateFile = "",
    [string]$StopFile = "",             # when this file appears the voice stops: at once, but tidily
    [string]$Voice = "",
    [int]$Rate = 1,
    [int]$Volume = 100,
    [switch]$Ai,
    [string]$Model = "claude-opus-5-5",
    [string]$Effort = "low",
    [double]$TimeoutSec = 6,
    [string]$Style = "",
    [string]$LogFile = "",
    [string]$Engine = "kokoro",         # qwen | chatterbox | kokoro | piper | windows
    [string]$PiperExe = "",
    [string]$PiperModel = "",
    [double]$LengthScale = 0.9,         # Piper: < 1 speaks faster
    [string]$KokoroDir = "",
    [string]$KokoroVoice = "bm_george",
    [string]$KokoroVoice2 = "bf_emma",     # second (colour) commentator
    [double]$KokoroSpeed = 1.1,
    [int]$KokoroThreads = 2,
    [int]$SlowSwitch = 0,                 # 1 = allow Kokoro (CPU) as a backup voice: if the GPU voice falls behind or will not start
    [string]$ChatterboxDir = "",
    [string]$QwenDir = "",
    [switch]$NoModel,                     # Qwen: only play recordings, never load the model (no graphics card)
    [double]$Pace = 1.0,                  # extra speaking speed (Chatterbox and Kokoro)
    [string]$ChatterboxModel = "turbo",   # turbo (fast) or standard (emotion dial, too slow in-game)
    [double]$KeepUpMargin = 0.5          # seconds of slack before Chatterbox counts as too slow
)

function Write-Log([string]$msg) {
    if ($LogFile) { try { Add-Content -Path $LogFile -Value ((Get-Date -Format "HH:mm:ss ") + $msg) -Encoding UTF8 } catch { } }
}

# Stay out of the game's way.
try { [System.Diagnostics.Process]::GetCurrentProcess().PriorityClass = [System.Diagnostics.ProcessPriorityClass]::BelowNormal } catch { }

Add-Type -TypeDefinition @"
public static class RcWav {
    // Returns {dataOffset, dataLength, sampleRate, channels, bitsPerSample} of a PCM WAV.
    public static int[] Info(byte[] b) {
        int rate = System.BitConverter.ToInt32(b, 24);
        int ch = System.BitConverter.ToInt16(b, 22);
        int bits = System.BitConverter.ToInt16(b, 34);
        int pos = 12;
        while (pos + 8 <= b.Length) {
            int size = System.BitConverter.ToInt32(b, pos + 4);
            if (b[pos] == 'd' && b[pos + 1] == 'a' && b[pos + 2] == 't' && b[pos + 3] == 'a') {
                int len = System.Math.Min(size, b.Length - pos - 8);
                return new int[] { pos + 8, len, rate, ch, bits };
            }
            pos += 8 + size + (size & 1);
        }
        return new int[] { 44, System.Math.Max(0, b.Length - 44), rate, ch, bits };
    }
    // Change the playback sample rate (raises pitch and pace together).
    public static void SetRate(byte[] b, int rate) {
        int ch = System.BitConverter.ToInt16(b, 22);
        int bits = System.BitConverter.ToInt16(b, 34);
        System.Array.Copy(System.BitConverter.GetBytes(rate), 0, b, 24, 4);
        System.Array.Copy(System.BitConverter.GetBytes(rate * ch * bits / 8), 0, b, 28, 4);
    }
    // Loudest 16-bit sample (0..32768).
    public static int Peak(byte[] b, int off, int len) {
        int end = System.Math.Min(b.Length - 1, off + len), p = 0;
        for (int i = off; i < end; i += 2) { int s = (short)(b[i] | (b[i + 1] << 8)); if (s < 0) s = -s; if (s > p) p = s; }
        return p;
    }
    // Scale 16-bit PCM samples in place.
    public static void Scale(byte[] b, int off, int len, double f) {
        int end = System.Math.Min(b.Length - 1, off + len);
        for (int i = off; i < end; i += 2) {
            int s = (short)(b[i] | (b[i + 1] << 8));
            int v = (int)(s * f);
            if (v > 32767) v = 32767; else if (v < -32768) v = -32768;
            b[i] = (byte)(v & 0xFF); b[i + 1] = (byte)((v >> 8) & 0xFF);
        }
    }
}
"@

# ---------------------------------------------------------------- Windows voice (fallback)
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$synth.Rate = [Math]::Max(-10, [Math]::Min(10, $Rate))
$picked = $false
if ($Voice) { try { $synth.SelectVoice($Voice); $picked = $true } catch { } }
if (-not $picked) {
    $voices = $synth.GetInstalledVoices() | Where-Object { $_.Enabled } | ForEach-Object { $_.VoiceInfo }
    $choice = $voices | Where-Object { $_.Culture.Name -like 'en-*' -and $_.Gender -eq 'Male' } | Select-Object -First 1
    if (-not $choice) { $choice = $voices | Where-Object { $_.Culture.Name -like 'en-*' } | Select-Object -First 1 }
    if ($choice) { try { $synth.SelectVoice($choice.Name) } catch { } }
}

# ---------------------------------------------------------------- game watch
# Keep a handle on the game (our parent process), so if the game disappears we can log
# how it ended: a normal exit or the kind of crash.
$game = $null
try {
    $ppid = (Get-CimInstance Win32_Process -Filter "ProcessId=$PID" -ErrorAction Stop).ParentProcessId
    $game = [Diagnostics.Process]::GetProcessById([int]$ppid)
    $null = $game.Handle          # opens the handle now; needed to read the exit code later
    $gameName = $game.ProcessName
} catch { $game = $null }

# ---------------------------------------------------------------- input and stopping
# Lines from the game are read in the background, so we can keep an eye on the stop file.
$reader = New-Object System.IO.StreamReader([Console]::OpenStandardInput(), (New-Object System.Text.UTF8Encoding $false))
$nextLine = $reader.ReadLineAsync()
$stopping = $false
$ttsReady = $false

function Test-Stop {
    if (-not $script:stopping) {
        if ($StopFile -and [IO.File]::Exists($StopFile)) { $script:stopping = $true }
        elseif ($script:game -and $script:game.HasExited) { $script:stopping = $true }
        if ($script:stopping -and $script:player) { try { $script:player.Stop() } catch { }; $script:playEnd = [DateTime]::MinValue }
    }
    return $script:stopping
}

# Waits for a reply of the voice engine: "ok", "timeout" or "stop". With -Clips it also
# plays ready-made clips the game asks for in the meantime.
function Wait-Reply($task, [int]$ms, [switch]$Clips) {
    $until = [DateTime]::UtcNow.AddMilliseconds($ms)
    while (-not $task.Wait(50)) {
        if (Test-Stop) { return "stop" }
        if ([DateTime]::UtcNow -gt $until) { return "timeout" }
        if ($Clips -and $script:nextLine.IsCompleted) {
            $l = $script:nextLine.Result
            if ($null -eq $l) { $script:stopping = $true; return "stop" }
            if ($l -match '"clip"\s*:') { Invoke-Clip $l; $script:nextLine = $script:reader.ReadLineAsync() }
        }
    }
    return "ok"
}

function Invoke-Clip([string]$json) {
    try {
        $c = $json | ConvertFrom-Json
        $file = Join-Path (Join-Path $QwenDir "clips") ([IO.Path]::GetFileName([string]$c.clip))
        if ($c.cut -and $script:player) { try { $script:player.Stop() } catch { }; $script:playEnd = [DateTime]::MinValue }
        if (Test-Path -LiteralPath $file) { Start-Playback $file ([int]$c.mood) $(if ($c.who) { [string]$c.who } else { "lead" }); Write-Log ("played ready-made " + $c.clip) }
        else { Write-Log ("clip not found: " + $file) }
    } catch { Write-Log ("clip failed: " + $_.Exception.Message) }
}

# Records a driver's name once; every later race uses the recording.
function Invoke-Record([string]$json) {
    if ($Engine -ne "qwen" -or -not $script:tts -or $script:tts.HasExited) { return }
    try {
        $m = $json | ConvertFrom-Json
        $dir = Join-Path $QwenDir "names"
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force $dir | Out-Null }
        $file = Join-Path $dir ([IO.Path]::GetFileName([string]$m.record))
        $req = @{ text = [string]$m.text; output_file = $file; piece = 1; mood = [int]$m.mood; tone = [string]$m.tone; who = "lead" }
        if ($m.bridge) { $req["bridge"] = [string]$m.bridge; $req["gain"] = [Math]::Round($MoodGain[1] * [Math]::Max(0, $Volume) / 100.0, 3) }
        $script:ttsIn.WriteLine(($req | ConvertTo-Json -Compress))
        $task = $script:tts.StandardOutput.ReadLineAsync()
        $r = Wait-Reply $task 30000
        if ($r -eq "timeout") {
            Write-Log "$Engine stopped responding - restarting it"
            try { $script:tts.Kill() } catch { }
            $script:tts = $null
            [void](Start-Tts)
        } elseif ($r -eq "ok" -and $null -eq $task.Result) {
            Write-Log "$Engine ended unexpectedly - starting it again"
            $script:tts = $null
            [void](Start-Tts)
        } elseif ($r -eq "ok") { Write-Log ("name recorded: " + $m.text) }
    } catch { Write-Log ("could not record a name: " + $_.Exception.Message) }
}

# Ends the voice engine without cutting off its work on the graphics card. Killing it is
# only the last resort: that has been followed by driver resets.
function Stop-Tts {
    if (-not $script:tts -or $script:tts.HasExited) { return }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    if ($StopFile -and $script:stopping) { try { [IO.File]::WriteAllText($StopFile, "stop") } catch { } }
    try { $script:ttsIn.Close() } catch { }
    $limit = if ($script:ttsReady) { 15000 } else { 75000 }     # still loading: it stops when that is done
    if ($script:tts.WaitForExit($limit)) { Write-Log ("voice engine closed by itself in {0:0.0}s" -f $sw.Elapsed.TotalSeconds) }
    else { Write-Log "voice engine did not close - ending it"; try { $script:tts.Kill() } catch { } }
    $script:tts = $null
}

# ---------------------------------------------------------------- neural engines (Kokoro / Piper)
$wavDir = Join-Path $env:TEMP "RaceCommentatorVoice"
New-Item -ItemType Directory -Force $wavDir | Out-Null
$wavIndex = 0
$tts = $null; $ttsIn = $null

function Start-Tts {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    if ($Engine -eq "kokoro") {
        $py = Join-Path $KokoroDir "python\python.exe"
        $script_ = Join-Path $KokoroDir "kokoro_engine.py"
        $modelF = Join-Path $KokoroDir "model\kokoro-v1.0.int8.onnx"
        $voicesF = Join-Path $KokoroDir "model\voices-v1.0.bin"
        if (-not ((Test-Path $py) -and (Test-Path $script_) -and (Test-Path $modelF))) { Write-Log "Kokoro not found in $KokoroDir"; return $false }
        $psi.FileName = $py
        $psi.Arguments = "-I `"$script_`" --model `"$modelF`" --voices `"$voicesF`" --voice $KokoroVoice --speed " +
            [string]::Format([Globalization.CultureInfo]::InvariantCulture, '{0:0.###}', $KokoroSpeed) + " --threads $KokoroThreads"
        $psi.WorkingDirectory = $KokoroDir
    } elseif ($Engine -eq "chatterbox") {
        $py = Join-Path $ChatterboxDir "python\python.exe"
        $script_ = Join-Path $ChatterboxDir "chatterbox_engine.py"
        if (-not ((Test-Path $py) -and (Test-Path $script_))) { Write-Log "Chatterbox not found in $ChatterboxDir"; return $false }
        $psi.FileName = $py
        $psi.Arguments = "-I `"$script_`" --model $ChatterboxModel --pace " + [string]::Format([Globalization.CultureInfo]::InvariantCulture, '{0:0.##}', $Pace) + " --voices `"" + (Join-Path $ChatterboxDir "voices") + "`""
        $psi.WorkingDirectory = $ChatterboxDir
    } elseif ($Engine -eq "qwen") {
        $py = Join-Path $QwenDir "python\python.exe"
        $script_ = Join-Path $QwenDir "qwen_engine.py"
        if (-not ((Test-Path $py) -and (Test-Path $script_))) { Write-Log "Qwen not found in $QwenDir"; return $false }
        $psi.FileName = $py
        $psi.Arguments = "-I `"$script_`" --pace " + [string]::Format([Globalization.CultureInfo]::InvariantCulture, '{0:0.##}', $Pace) + " --voices `"" + (Join-Path $QwenDir "voices") + "`""
        if ($StopFile) { $psi.Arguments += " --stop-file `"$StopFile`"" }
        if ($NoModel) { $psi.Arguments += " --no-model" }
        $psi.WorkingDirectory = $QwenDir
    } elseif ($Engine -eq "piper") {
        if (-not ($PiperExe -and (Test-Path $PiperExe) -and $PiperModel -and (Test-Path $PiperModel))) { Write-Log "Piper not found"; return $false }
        $psi.FileName = $PiperExe
        $psi.Arguments = "--model `"$PiperModel`" --json-input --length_scale " +
            [string]::Format([Globalization.CultureInfo]::InvariantCulture, '{0:0.###}', $LengthScale) + " --sentence_silence 0.15"
        $psi.WorkingDirectory = Split-Path $PiperExe
    } else { return $false }
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [Text.Encoding]::UTF8
    try {
        $p = [System.Diagnostics.Process]::Start($psi)
        try { $p.PriorityClass = [System.Diagnostics.ProcessPriorityClass]::BelowNormal } catch { }
        $p.BeginErrorReadLine()
        $script:ttsIn = New-Object System.IO.StreamWriter($p.StandardInput.BaseStream, (New-Object System.Text.UTF8Encoding $false))
        $script:ttsIn.AutoFlush = $true
        $script:tts = $p
        $script:ttsReady = $false
        if ($Engine -ne "piper") {
            # wait for the model to load (Chatterbox takes a while on the first start)
            $task = $p.StandardOutput.ReadLineAsync()
            $r = Wait-Reply $task 150000 -Clips
            if ($r -eq "stop") { return $false }
            $first = if ($r -eq "ok") { $task.Result } else { $r }
            if ($first -ne "READY") {
                Write-Log "$Engine failed to start: $first"
                try { if (-not $p.HasExited) { $p.Kill() } } catch { }
                $script:tts = $null
                return $false
            }
        }
        $script:ttsReady = $true
        Write-Log ("$Engine voice engine started" + $(if ($NoModel) { ": recordings only, nothing on the graphics card" } else { "" }))
        return $true
    } catch {
        Write-Log ("Could not start ${Engine}: " + $_.Exception.Message)
        return $false
    }
}

# Delivery per excitement level (0 calm .. 3 huge): pace, pitch (via sample rate), loudness.
$MoodSpeed = @(0.93, 1.0, 1.05, 1.09)
$MoodPitch = @(0.985, 1.0, 1.025, 1.045)
$MoodGain  = @(0.78, 0.88, 0.97, 1.0)     # loudest peak as a fraction of full scale

# Chatterbox shares the graphics card with the game. If it takes longer to make
# a line than to say it (2 of the last 3 lines), commentary would fall behind:
# switch to Kokoro (CPU) for the rest of the session.
$slowLines = New-Object System.Collections.Generic.List[bool]
function Test-KeepingUp([string]$wav, [double]$genSecs) {
    try {
        $len = (Get-Item $wav).Length
        $audioSecs = [Math]::Max(0.5, ($len - 44) / 48000.0)     # 24 kHz, 16-bit mono
        $script:slowLines.Add($genSecs -gt $audioSecs + $KeepUpMargin)
        while ($script:slowLines.Count -gt 3) { $script:slowLines.RemoveAt(0) }
        $slow = @($script:slowLines | Where-Object { $_ }).Count
        if ($slow -ge 2) {
            Write-Log ("$Engine can't keep up during the game ({0:0.0}s for {1:0.0}s of speech) - switching to Kokoro" -f $genSecs, $audioSecs)
            try { $script:ttsIn.Close(); if (-not $script:tts.WaitForExit(3000)) { $script:tts.Kill() } } catch { }
            $script:tts = $null
            $script:Engine = "kokoro"
            [void](Start-Tts)
        }
    } catch { }
}

# Generates a WAV for $text and returns its path, or $null.
function New-SpeechWav([string]$text, [int]$prio, [string]$who = "lead", [int]$mood = 1, [string]$tone = "", [string]$parts = "", [string]$bridge = "", [int]$cut = 0, [int]$over = 0, [string]$ear = "") {
    $script:wavIndex = ($script:wavIndex + 1) % 6
    $wav = Join-Path $wavDir ("line{0}.wav" -f $script:wavIndex)
    if ($script:tts -and -not $script:tts.HasExited) {
        $req = @{ text = $text; output_file = $wav }
        $req["mood"] = $mood
        $req["who"] = $who
        if ($tone) { $req["tone"] = $tone }
        if ($Engine -eq "kokoro") {
            # pace by excitement; the pitch lift at playback also speeds it up, so allow for that
            $req["speed"] = $KokoroSpeed * $Pace * $MoodSpeed[$mood] / $MoodPitch[$mood]
            $req["voice"] = if ($who -eq "colour") { $KokoroVoice2 } elseif ($who -eq "engineer") { "am_michael" } else { $KokoroVoice }
        }
        if ($Engine -eq "qwen" -and [Math]::Abs($Pace - 1.0) -lt 0.01) {
            # Qwen plays the line itself while it is still being made: heard about a second after this.
            $req.Remove("output_file")
            $req["play"] = 1
            if ($parts) { $req["parts"] = $parts }
            if ($bridge) { $req["bridge"] = $bridge }
            if ($cut) { $req["cut"] = 1 }
            if ($over) { $req["over"] = 1 }
            if ($ear) { $req["ear"] = $ear }
            $req["gain"] = [Math]::Round($MoodGain[$mood] * [Math]::Max(0, $Volume) / 100.0, 3)
            Wait-PlaybackEnd                     # a Windows-voice line from a fallback must finish first
            try {
                $sw = [Diagnostics.Stopwatch]::StartNew()
                $script:ttsIn.WriteLine(($req | ConvertTo-Json -Compress))
                $task = $script:tts.StandardOutput.ReadLineAsync()
                $r = Wait-Reply $task 30000
                if ($r -eq "stop") { return $null }
                if ($r -eq "timeout") {
                    Write-Log "$Engine stopped responding - restarting it"
                    try { $script:tts.Kill() } catch { }
                    $script:tts = $null
                    [void](Start-Tts)
                } else {
                    $out = [string]$task.Result
                    if ($out.StartsWith("PLAYED")) {
                        $n = $out.Split(" ")
                        $ci = [Globalization.CultureInfo]::InvariantCulture
                        $dry = if ($n.Count -gt 4) { [double]::Parse($n[4], $ci) } else { 0 }
                        if ($parts -and $n[1] -eq "0.00") { Write-Log ("ready-made line, {0}s{1}" -f $n[2], $(if ($who -ne "lead") { ", $who" } else { "" })) }
                        else { Write-Log ("line made in {0:0.0}s for {1:0.0}s of speech, heard after {2:0.0}s{3} ({4}, mood {5}{6})" -f
                            [double]::Parse($n[1], $ci), [double]::Parse($n[2], $ci), [double]::Parse($n[3], $ci),
                            $($(if ($dry -ge 0.05) { ", gaps {0:0.0}s" -f $dry } else { "" }) + $(if ($n.Count -gt 5 -and $n[5] -ne "0") { ", {0} ready-made before it" -f $n[5] } else { "" })),
                            $(if ($tone) { $tone } else { "-" }), $mood, $(if ($who -eq "engineer") { ", engineer" } else { "" })) }
                        $script:lastWho = $who
                        return "*played*"
                    }
                }
            } catch {
                Write-Log ("$Engine failed: " + $_.Exception.Message)
            }
            $req["output_file"] = $wav           # not played: the Windows voice below says it
        } else { try {
            $sw = [Diagnostics.Stopwatch]::StartNew()
            $script:ttsIn.WriteLine(($req | ConvertTo-Json -Compress))
            $task = $script:tts.StandardOutput.ReadLineAsync()
            $r = Wait-Reply $task 20000
            if ($r -eq "stop") { return $null }
            if ($r -eq "timeout") {
                Write-Log "$Engine stopped responding - restarting it"
                try { $script:tts.Kill() } catch { }
                $script:tts = $null
                [void](Start-Tts)
            } else {
                $out = $task.Result
                if ($out -and $out -ne "ERROR" -and (Test-Path $wav)) {
                    $audioSecs = ((Get-Item $wav).Length - 44) / 48000.0
                    Write-Log ("line made in {0:0.0}s for {1:0.0}s of speech ({2}, mood {3}{4})" -f $sw.Elapsed.TotalSeconds, $audioSecs, $(if ($tone) { $tone } else { "-" }), $mood, $(if ($who -eq "engineer") { ", engineer" } else { "" }))
                    if ($SlowSwitch -and ($Engine -eq "chatterbox" -or $Engine -eq "qwen")) { Test-KeepingUp $wav $sw.Elapsed.TotalSeconds }
                    return $wav
                }
            }
        } catch {
            Write-Log ("$Engine failed: " + $_.Exception.Message)
        } }
    }
    # Fallback: Windows voice to a WAV file.
    try {
        $synth.SetOutputToWaveFile($wav)
        $synth.Speak($text)
        $synth.SetOutputToNull()
        return $wav
    } catch {
        try { $synth.SetOutputToNull() } catch { }
        return $null
    }
}

# ---------------------------------------------------------------- playback (non-blocking)
$player = $null; $playStream = $null
$playEnd = [DateTime]::MinValue

function Wait-PlaybackEnd {
    while ([DateTime]::UtcNow -lt $script:playEnd -and -not (Test-Stop)) { Start-Sleep -Milliseconds 15 }
}

$lastWho = "lead"
function Start-Playback([string]$wav, [int]$mood = 1, [string]$who = "lead") {
    $bytes = [IO.File]::ReadAllBytes($wav)
    $info = [RcWav]::Info($bytes)
    if ($info[4] -eq 16) {
        # loudness by excitement, then the user's volume
        $peak = [Math]::Max(1, [RcWav]::Peak($bytes, $info[0], $info[1]))
        $f = [Math]::Min(4.0, (32767.0 * $MoodGain[$mood]) / $peak) * ([Math]::Max(0, $Volume) / 100.0)
        [RcWav]::Scale($bytes, $info[0], $info[1], $f)
        if ($MoodPitch[$mood] -ne 1.0 -and $Engine -eq "kokoro") {
            [RcWav]::SetRate($bytes, [int]($info[2] * $MoodPitch[$mood]))
            $info = [RcWav]::Info($bytes)
        }
    } elseif ($Volume -lt 100) { [RcWav]::Scale($bytes, $info[0], $info[1], [Math]::Max(0, $Volume) / 100.0) }
    $bytesPerSec = [Math]::Max(1, $info[2] * $info[3] * ($info[4] / 8))
    $secs = $info[1] / $bytesPerSec
    # Team radio cuts in over the commentator (like TV cutting to the radio), unless he is about to finish.
    if ($who -eq "engineer" -and $script:lastWho -ne "engineer" -and $script:player -and
        ($script:playEnd - [DateTime]::UtcNow).TotalSeconds -gt 1.2) {
        try { $script:player.Stop() } catch { }
        $script:playEnd = [DateTime]::UtcNow
    }
    Wait-PlaybackEnd
    if ($who -ne $script:lastWho) { Start-Sleep -Milliseconds 180 }   # natural hand-over between voices
    $script:lastWho = $who
    if ($script:player) { try { $script:player.Dispose(); $script:playStream.Dispose() } catch { } }
    $script:playStream = New-Object System.IO.MemoryStream(, $bytes)
    $script:player = New-Object System.Media.SoundPlayer($script:playStream)
    $script:player.Play()                       # asynchronous
    $script:playEnd = [DateTime]::UtcNow.AddSeconds($secs + 0.2)
}

if ($Engine -ne "windows") {
    $ok = (Start-Tts) -or $stopping
    if (-not $ok -and $Engine -eq "qwen" -and -not $NoModel) {
        Write-Log "Falling back to Chatterbox"
        $Engine = "chatterbox"
        $ok = (Start-Tts) -or $stopping
    }
    if (-not $ok -and $Engine -eq "chatterbox" -and $SlowSwitch) {   # Kokoro loads the CPU: only if allowed
        Write-Log "Falling back to Kokoro"
        $Engine = "kokoro"
        $ok = (Start-Tts) -or $stopping
    }
    if (-not $ok) { Write-Log "Falling back to the Windows voice" }
}

# ---------------------------------------------------------------- Claude setup
$http = $null
$authHeader = $null
$recent = New-Object System.Collections.Generic.List[string]
$aiFailures = 0

if ($Ai) {
    $key = [Environment]::GetEnvironmentVariable("ANTHROPIC_API_KEY")
    if (-not $key) { $key = [Environment]::GetEnvironmentVariable("ANTHROPIC_API_KEY", "User") }
    if ($key) {
        $authHeader = @("x-api-key", $key)
    } else {
        # Fall back to a browser sign-in made with the Anthropic CLI (ant auth login).
        $ant = Get-Command ant -ErrorAction SilentlyContinue
        if ($ant) {
            try {
                $tok = (& ant auth print-credentials --access-token 2>$null | Out-String).Trim()
                if ($tok) { $authHeader = @("Authorization", "Bearer $tok") }
            } catch { }
        }
    }
    if ($authHeader) {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Add-Type -AssemblyName System.Net.Http
        $http = New-Object System.Net.Http.HttpClient
        $http.Timeout = [TimeSpan]::FromSeconds([Math]::Max(1, $TimeoutSec))
        $http.DefaultRequestHeaders.TryAddWithoutValidation($authHeader[0], $authHeader[1]) | Out-Null
        $http.DefaultRequestHeaders.TryAddWithoutValidation("anthropic-version", "2026-10-21") | Out-Null
        Write-Log "AI mode on, model $Model"
    } else {
        Write-Log "AI mode requested but no ANTHROPIC_API_KEY (or ant sign-in) found - using built-in lines"
    }
}

$systemPrompt = @"
You are a live TV motor racing commentator calling a race in Assetto Corsa as it happens.
You get the event that just happened, the current race situation, and your last few lines.
Reply with ONE short spoken line of commentary (at most 25 words), English only.
Rules:
- It is read aloud by a text-to-speech voice: plain words only, no emojis, no markdown, no quotation marks, no stage directions.
- Write positions as words (third, not P3). Say lap times the way a commentator would (one thirty-two point four).
- Use only the facts you are given. Never invent crashes, penalties, team radio, weather or history.
- Match the energy to the moment: big excitement for lead changes, the start and the finish; calm for routine updates.
- Don't repeat the wording or openings of your recent lines.
- Refer to drivers by the names given.
$Style
"@

function Get-AiLine([string]$eventText, [string]$ctx) {
    if (-not $http) { return $null }
    if ($aiFailures -ge 5) { return $null }   # stop trying after repeated failures
    $recentText = if ($recent.Count -gt 0) { ($recent | ForEach-Object { "- $_" }) -join "`n" } else { "(none yet)" }
    $userMsg = "Race situation:`n$ctx`n`nYour recent lines:`n$recentText`n`nWhat just happened: $eventText`n`nYour line:"
    $body = @{
        model         = $Model
        max_tokens    = 1024
        output_config = @{ effort = $Effort }
        system        = $systemPrompt
        messages      = @(@{ role = "user"; content = $userMsg })
    }
    $useFallback = $Model -match '^claude-(opus-5|sonnet-5-5|fable-5)'
    if ($useFallback) { $body["fallbacks"] = "default" }
    $json = $body | ConvertTo-Json -Depth 8 -Compress
    try {
        $req = New-Object System.Net.Http.HttpRequestMessage([System.Net.Http.HttpMethod]::Post, "https://api.anthropic.com/v1/messages")
        $req.Content = New-Object System.Net.Http.StringContent($json, [Text.Encoding]::UTF8, "application/json")
        if ($useFallback) { $req.Headers.TryAddWithoutValidation("anthropic-beta", "server-side-fallback-2026-07-01") | Out-Null }
        $resp = $http.SendAsync($req).GetAwaiter().GetResult()
        $bytes = $resp.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
        $raw = [Text.Encoding]::UTF8.GetString($bytes)
        if (-not $resp.IsSuccessStatusCode) {
            $script:aiFailures++
            Write-Log ("API error " + [int]$resp.StatusCode + ": " + $raw.Substring(0, [Math]::Min(300, $raw.Length)))
            return $null
        }
        $data = $raw | ConvertFrom-Json
        if ($data.stop_reason -eq "refusal") { return $null }
        $text = (($data.content | Where-Object { $_.type -eq "text" } | ForEach-Object { $_.text }) -join " ").Trim()
        $text = ($text -replace '[\r\n]+', ' ' -replace '["*_#]', '').Trim()
        $script:aiFailures = 0
        if ($text) { return $text }
    } catch {
        Write-Log ("AI request failed or timed out: " + $_.Exception.Message)
    }
    return $null
}

# Log any script error instead of dying silently, and keep going.
trap { Write-Log ("helper error at line {0}: {1}" -f $_.InvocationInfo.ScriptLineNumber, $_.Exception.Message); continue }

function Write-GameExit {
    if (-not $game) { return }
    try {
        if (-not $game.WaitForExit(3000)) { Write-Log "the game is still running (only the app stopped)"; return }
        $hex = "{0:X8}" -f [int]$game.ExitCode      # e.g. C0000005
        $what = switch ($hex) {
            "00000000" { "closed normally" }
            "00000001" { "closed with an error" }
            "00000003" { "aborted (a fatal error inside the game or an app)" }
            "C0000005" { "CRASHED: access violation" }
            "C00000FD" { "CRASHED: stack overflow" }
            "C0000374" { "CRASHED: heap corruption" }
            "C0000409" { "CRASHED: fast fail / security check" }
            "C0000017" { "CRASHED: out of memory" }
            "E06D7363" { "CRASHED: unhandled C++ exception" }
            "887A0005" { "CRASHED: graphics device removed" }
            default    { "ended" }
        }
        Write-Log ("game ({0}, pid {1}) {2} - exit code 0x{3}" -f $gameName, $game.Id, $what, $hex)
    } catch { Write-Log ("could not read the game's exit code: " + $_.Exception.Message) }
}

# ---------------------------------------------------------------- main loop
$count = 0
if ($StateFile -and -not (Test-Stop)) { [IO.File]::WriteAllText($StateFile, "0") }

while (-not (Test-Stop)) {
    if ($nextLine.IsFaulted) { break }
    if (-not $nextLine.Wait(50)) { continue }
    $line = $nextLine.Result
    if ($null -eq $line) { break }
    $nextLine = $reader.ReadLineAsync()
    if ($line -match '"clip"\s*:') { Invoke-Clip $line; continue }
    if ($line -match '"record"\s*:') { Invoke-Record $line; continue }
    $line = $line.Trim([char]0xFEFF, [char]0x20, [char]0x09)
    $spoken = ""
    if ($line) {
        $eventText = $line; $ctx = ""; $prio = 20; $who = "lead"; $mood = 1; $tone = ""; $parts = ""; $bridge = ""; $cut = 0; $over = 0; $ear = ""
        if ($line.StartsWith("{")) {
            try {
                $msg = $line | ConvertFrom-Json
                $eventText = [string]$msg.text; $ctx = [string]$msg.ctx
                if ($msg.prio) { $prio = [int]$msg.prio }
                if ($msg.who) { $who = [string]$msg.who }
                if ($msg.tone) { $tone = [string]$msg.tone }
                if ($msg.parts) { $parts = [string]$msg.parts }
                if ($msg.bridge) { $bridge = [string]$msg.bridge }
                if ($msg.cut) { $cut = 1 }
                if ($msg.over) { $over = 1 }
                if ($msg.ear) { $ear = [string]$msg.ear }
                if ($null -ne $msg.mood) { $mood = [Math]::Max(0, [Math]::Min(3, [int]$msg.mood)) }
            } catch { }
        }
        $spoken = $eventText
        if ($http -and $who -eq "lead") {
            $aiText = Get-AiLine $eventText $ctx      # runs while the previous line is still playing
            if ($aiText) { $spoken = $aiText }
        }
        $recent.Add($spoken); while ($recent.Count -gt 6) { $recent.RemoveAt(0) }
        $wav = New-SpeechWav $spoken $prio $who $mood $tone $parts $bridge $cut $over $ear   # also overlaps the previous line's playback
        if ($wav -and $wav -ne "*played*") { try { Start-Playback $wav $mood $who } catch { Write-Log ("playback failed: " + $_.Exception.Message) } }
    }
    $count++
    # Tell the app this line has started, so it can send the next one to prepare.
    if ($StateFile -and -not (Test-Stop)) { try { [IO.File]::WriteAllText($StateFile, "$count`t$spoken", [Text.Encoding]::UTF8) } catch { } }
}
$asked = $StopFile -and [IO.File]::Exists($StopFile)
$stopping = $true                                # nothing left to say: whoever was listening is gone
if ($player) { try { $player.Stop() } catch { } }
Stop-Tts
if ($asked) { Write-Log "voice stopped (switched off, or the session ended)" }
else { Write-Log "lost the connection to the game (it closed or crashed) - stopping" }
Write-GameExit
if ($http) { $http.Dispose() }
$synth.Dispose()
foreach ($f in $StateFile, $StopFile) { if ($f) { try { [IO.File]::Delete($f) } catch { } } }
[Environment]::Exit(0)
