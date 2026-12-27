# Race Commentator - one-click installer and updater.
#
#   1. finds Assetto Corsa (Steam libraries; asks if it can't)
#   2. copies the app to apps\python\RaceCommentator (an update keeps your config.ini and voices)
#   3. turns the app on in Documents\Assetto Corsa\cfg\python.ini
#   4. runs install_voice.ps1: Python, packages and the voice model, inside the app folder
#
# Usage: extract the zip anywhere, then double-click Install.bat.
param(
    [string]$AcPath = "",       # Assetto Corsa folder, if it isn't found by itself
    [string]$Documents = "",    # Documents folder, if it isn't the normal one
    [switch]$NoVoice            # install or update the app only, not the voice
)

$ErrorActionPreference = "Stop"
$From = Split-Path -Parent $MyInvocation.MyCommand.Path

function Say([string]$msg) { Write-Host ""; Write-Host $msg -ForegroundColor Cyan }
function Ok([string]$msg) { Write-Host "      $msg" -ForegroundColor Green }
function Fail([string]$msg) { Write-Host ""; Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }
function Test-Ac([string]$p) { return [bool]($p -and (Test-Path -LiteralPath (Join-Path $p "acs.exe")) -and (Test-Path -LiteralPath (Join-Path $p "apps\python"))) }

function Find-Ac {
    $p = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $From))     # already extracted into apps\python?
    if (Test-Ac $p) { return $p }
    $steam = @()
    foreach ($k in @("HKCU:\Software\Valve\Steam", "HKLM:\SOFTWARE\WOW6432Node\Valve\Steam")) {
        $v = Get-ItemProperty $k -ErrorAction SilentlyContinue
        if ($v.SteamPath) { $steam += $v.SteamPath }
        if ($v.InstallPath) { $steam += $v.InstallPath }
    }
    $libs = @($steam)
    foreach ($s in $steam) {
        $vdf = Join-Path $s "steamapps\libraryfolders.vdf"
        if (Test-Path -LiteralPath $vdf) {
            foreach ($m in [regex]::Matches([IO.File]::ReadAllText($vdf), '"path"\s+"([^"]+)"')) { $libs += $m.Groups[1].Value.Replace("\\", "\") }
        }
    }
    foreach ($l in $libs) {
        $p = Join-Path ($l.Replace("/", "\")) "steamapps\common\assettocorsa"
        if (Test-Ac $p) { return $p }
    }
    return $null
}

Write-Host "Race Commentator - installer" -ForegroundColor White
foreach ($f in "RaceCommentator.py", "engineer.py", "coach.py", "championship.py", "phrases.py", "library.py", "ready.py", "field.py", "speaker.ps1", "install_voice.ps1", "qwen\qwen_engine.py") {
    if (-not (Test-Path -LiteralPath (Join-Path $From $f))) { Fail "$f is missing. Extract the whole zip first, then run Install.bat from the extracted folder." }
}

# ---------------------------------------------------------------- 1. the game
Say "Looking for Assetto Corsa"
if ($AcPath) { if (-not (Test-Ac $AcPath)) { Fail "no Assetto Corsa in: $AcPath" } }
else {
    $AcPath = Find-Ac
    while (-not $AcPath) {
        Write-Host "      Not found. Open Steam > right-click Assetto Corsa > Manage > Browse local files,"
        $a = (Read-Host "      and paste that folder here (empty = cancel)").Trim().Trim('"')
        if (-not $a) { Fail "cancelled." }
        if (Test-Ac $a) { $AcPath = $a }
    }
}
$AcPath = (Resolve-Path -LiteralPath $AcPath).ProviderPath
Ok $AcPath
if (Get-Process acs -ErrorAction SilentlyContinue) { Fail "Assetto Corsa is running. Close it, then run this again." }

# ---------------------------------------------------------------- 2. the app
Say "Copying the app"
$To = Join-Path $AcPath "apps\python\RaceCommentator"
$cfg = Join-Path $To "config.ini"
if ($From.TrimEnd("\") -eq $To) { Ok "already in place" }
else {
    $update = Test-Path -LiteralPath (Join-Path $To "RaceCommentator.py")
    foreach ($src in Get-ChildItem -LiteralPath $From -Recurse -File) {
        $rel = $src.FullName.Substring($From.TrimEnd("\").Length + 1)
        $dest = Join-Path $To $rel
        $mine = ($rel -eq "config.ini") -or ($rel -like "*\voices\*")
        if ($mine -and (Test-Path -LiteralPath $dest)) { continue }              # keep the user's own settings and voices
        New-Item -ItemType Directory -Force (Split-Path -Parent $dest) | Out-Null
        Copy-Item -LiteralPath $src.FullName $dest -Force
    }
    if ($update) { Ok "updated (your config.ini was kept)" } else { Ok "installed in $To" }
}
$c = [IO.File]::ReadAllText($cfg)
if ($c -notmatch "(?m)^\s*\[engineer\]") {
    [IO.File]::WriteAllText($cfg, $c.TrimEnd() + "`r`n`r`n[engineer]`r`n; Race engineer on team radio. 1 = on, 0 = off.`r`nenabled = 1`r`n", (New-Object Text.UTF8Encoding $false))
    Ok "added the race engineer setting to config.ini"
}

# ---------------------------------------------------------------- 3. turn it on
Say "Turning the app on"
if (-not $Documents) { $Documents = [Environment]::GetFolderPath("MyDocuments") }
$cfgDir = Join-Path $Documents "Assetto Corsa\cfg"
$ini = Join-Path $cfgDir "python.ini"
if (-not (Test-Path -LiteralPath $cfgDir)) {
    Write-Host "      Assetto Corsa hasn't been started yet on this PC. Start it once, then tick RaceCommentator" -ForegroundColor Yellow
    Write-Host "      in Content Manager: Settings > Assetto Corsa > Python apps." -ForegroundColor Yellow
} else {
    $t = if (Test-Path -LiteralPath $ini) { [IO.File]::ReadAllText($ini) } else { "" }
    $section = [regex]'(?im)^\[RACECOMMENTATOR\][^\[]*'
    $m = $section.Match($t)
    if ($m.Success -and $m.Value -match '(?im)^\s*ACTIVE\s*=\s*1\s*$') { Ok "already on" }
    else {
        if ($t) { Copy-Item -LiteralPath $ini "$ini.racecommentator.bak" -Force }
        $new = "[RACECOMMENTATOR]`r`nACTIVE=1`r`n"
        if ($m.Success) { $t = $t.Substring(0, $m.Index) + $new + "`r`n" + $t.Substring($m.Index + $m.Length) }
        elseif ($t.Trim()) { $t = $t.TrimEnd() + "`r`n`r`n" + $new }
        else { $t = $new }
        [IO.File]::WriteAllText($ini, $t, (New-Object Text.UTF8Encoding $false))
        Ok "on (python.ini)"
    }
}

# ---------------------------------------------------------------- 4. the voice
if ($NoVoice) { Say "Done (voice setup skipped)."; exit 0 }
Say "Setting up the voice"
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $To "install_voice.ps1")
exit $LASTEXITCODE
