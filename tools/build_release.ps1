# Builds the release zip: dist\RaceCommentator-<version>.zip, laid out exactly as it goes in
# assettocorsa\apps\python\RaceCommentator. Large downloads (Python, packages, model) are not
# included: Install.bat fetches them.
param([Parameter(Mandatory = $true)][string]$Version)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$stage = Join-Path $root "dist\stage\RaceCommentator"
if (Test-Path (Join-Path $root "dist\stage")) { Remove-Item (Join-Path $root "dist\stage") -Recurse -Force }
$files = @{
    "RaceCommentator.py" = ""; "speaker.ps1" = ""; "trackmap.py" = ""; "phrases.py" = ""; "config.ini" = "";
    "README.md" = ""; "INSTALL.md" = ""; "Install.bat" = ""; "install.ps1" = ""; "Install-Voice.bat" = ""; "install_voice.ps1" = "";
    "qwen_engine.py" = "qwen"; "qwen\requirements.txt" = "qwen";
    "qwen\voices\commentator.wav" = "qwen\voices"; "qwen\voices\commentator.txt" = "qwen\voices";
    "qwen\voices\engineer.wav" = "qwen\voices"; "qwen\voices\engineer.txt" = "qwen\voices"; "engineer.py" = ""; "coach.py" = ""; "championship.py" = "";
    "library.py" = ""; "ready.py" = ""; "field.py" = "";
    "qwen\voices\analyst.wav" = "qwen\voices"; "qwen\voices\analyst.txt" = "qwen\voices";
    "kokoro_engine.py" = "kokoro";
    "chatterbox_engine.py" = "chatterbox"; "chatterbox\voices\lead.wav" = "chatterbox\voices"
}
foreach ($f in $files.Keys) {
    $dest = Join-Path $stage $files[$f]
    New-Item -ItemType Directory -Force $dest | Out-Null
    Copy-Item (Join-Path $root $f) $dest
}
New-Item -ItemType Directory -Force (Join-Path $stage "qwen\clips") | Out-Null
Copy-Item (Join-Path $root "qwen\clips\*.wav") (Join-Path $stage "qwen\clips")
New-Item -ItemType Directory -Force (Join-Path $stage "qwen\library") | Out-Null
$lines = @(Get-ChildItem (Join-Path $root "qwen\library") -Filter *.ogg -ErrorAction SilentlyContinue)
if ($lines.Count -lt 2500) { throw "qwen\library has only $($lines.Count) recordings: run tools\make_library.py first" }
$lines | Copy-Item -Destination (Join-Path $stage "qwen\library")
foreach ($d in "qwen", "chatterbox") { Copy-Item (Join-Path $root "pace.py") (Join-Path $stage $d) }
$zip = Join-Path $root ("dist\RaceCommentator-" + $Version + ".zip")
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path $stage -DestinationPath $zip
Write-Host ("built " + $zip + " (" + [Math]::Round((Get-Item $zip).Length / 1KB) + " KB)")
