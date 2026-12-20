# Race Commentator - voice installer (Qwen3-TTS).
#
# Sets up everything the Qwen voice needs inside this app's "qwen" folder:
#   1. a private copy of Python 3.12 (qwen\python)   - from python.org
#   2. the Python packages in qwen\requirements.txt  - from pypi.org / pytorch.org
#   3. the voice model Qwen3-TTS-12Hz-0.6B-Base      - from huggingface.co (skipped if already there)
# Nothing is installed outside the app folder. Run it again any time: finished steps are skipped.
#
# Usage: double-click Install-Voice.bat (or: powershell -ExecutionPolicy Bypass -File install_voice.ps1)
param(
    [switch]$SkipModel      # set up Python and packages only; put the model in place yourself
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"       # much faster downloads in Windows PowerShell
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$App = Split-Path -Parent $MyInvocation.MyCommand.Path
$Qwen = Join-Path $App "qwen"
$PyDir = Join-Path $Qwen "python"
$Py = Join-Path $PyDir "python.exe"
$ModelName = "Qwen3-TTS-12Hz-0.6B-Base"
$ModelDir = Join-Path $Qwen ("models\" + $ModelName)
$HfDir = Join-Path $Qwen ("hf\hub\models--Qwen--" + $ModelName + "\snapshots")    # where older setups keep the model
$HaveModel = (Test-Path (Join-Path $ModelDir "config.json")) -or (Test-Path (Join-Path $HfDir "*\model.safetensors"))
$PyVersion = "3.12.10"

function Step([string]$n, [string]$msg) { Write-Host ""; Write-Host "[$n/4] $msg" -ForegroundColor Cyan }
function Ok([string]$msg) { Write-Host "      $msg" -ForegroundColor Green }
function Fail([string]$msg) { Write-Host ""; Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }
function Get-File([string]$url, [string]$dest) {
    for ($try = 1; $try -le 3; $try++) {
        try { Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing; return }
        catch { if ($try -eq 3) { Fail ("download failed: $url`n       " + $_.Exception.Message) } ; Start-Sleep 3 }
    }
}

Write-Host "Race Commentator - voice installer" -ForegroundColor White
Write-Host "App folder: $App"
if (-not (Test-Path (Join-Path $App "RaceCommentator.py"))) { Fail "run this from the RaceCommentator app folder." }
if (-not (Test-Path (Join-Path $Qwen "qwen_engine.py"))) { Fail "qwen\qwen_engine.py is missing - extract the whole release zip again." }

# ---------------------------------------------------------------- 1. checks
Step 1 "Checking this PC"
$gpu = $null
try { $gpu = (& nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>$null) | Select-Object -First 1 } catch { }
if ($gpu) { Ok "NVIDIA graphics card: $gpu" }
else { Write-Host "      WARNING: no NVIDIA graphics card found. The Qwen voice needs one (it then falls back to the Windows voice)." -ForegroundColor Yellow }
$drive = (Get-Item $App).PSDrive
$freeGB = [Math]::Round($drive.Free / 1GB, 1)
$needGB = if (Test-Path $Py) { 1 } elseif ($SkipModel -or $HaveModel) { 7 } else { 10 }
if ($freeGB -lt $needGB) { Fail "only $freeGB GB free on $($drive.Name):, about $needGB GB is needed." }
Ok "$freeGB GB free on $($drive.Name):"

# ---------------------------------------------------------------- 2. Python
Step 2 "Python $PyVersion (private copy in qwen\python)"
if (Test-Path $Py) {
    Ok "already installed"
} else {
    New-Item -ItemType Directory -Force $PyDir | Out-Null
    $zip = Join-Path $env:TEMP "rc-python-$PyVersion.zip"
    Write-Host "      downloading Python from python.org..."
    Get-File "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-embed-amd64.zip" $zip
    Expand-Archive $zip $PyDir -Force
    Remove-Item $zip -ErrorAction SilentlyContinue
    $pth = Get-ChildItem $PyDir -Filter "python*._pth" | Select-Object -First 1
    (Get-Content $pth.FullName) -replace '^#\s*import site', 'import site' | Set-Content $pth.FullName -Encoding ascii
    $gp = Join-Path $env:TEMP "rc-get-pip.py"
    Write-Host "      setting up pip..."
    Get-File "https://bootstrap.pypa.io/get-pip.py" $gp
    & $Py -I $gp --no-warn-script-location -q
    if ($LASTEXITCODE -ne 0) { Fail "could not set up pip." }
    Remove-Item $gp -ErrorAction SilentlyContinue
    Ok "installed"
}

# ---------------------------------------------------------------- 3. packages
Step 3 "Voice packages (PyTorch with CUDA, Qwen3-TTS) - about 3 GB, this takes a while"
& $Py -I -m pip install -r (Join-Path $Qwen "requirements.txt") --no-warn-script-location --disable-pip-version-check
if ($LASTEXITCODE -ne 0) { Fail "package install failed (see the messages above). Check your internet connection and run it again." }
& $Py -I -c "import torch, faster_qwen3_tts; print('      PyTorch', torch.__version__, '- GPU ready' if torch.cuda.is_available() else '- NO GPU (CUDA) available')"
if ($LASTEXITCODE -ne 0) { Fail "the packages did not load." }
Ok "installed"

# ---------------------------------------------------------------- 4. model
Step 4 "Voice model $ModelName (about 2.3 GB)"
if ($HaveModel) {
    Ok "already there"
} elseif ($SkipModel) {
    Write-Host "      skipped. Put the model files in:  $ModelDir" -ForegroundColor Yellow
    Write-Host "      (see INSTALL.md, 'Downloading the model yourself')" -ForegroundColor Yellow
} else {
    Write-Host "      downloading from huggingface.co/Qwen/$ModelName ..."
    $env:HF_HUB_DISABLE_TELEMETRY = "1"
    & $Py -I -c "import sys; from huggingface_hub import snapshot_download; snapshot_download('Qwen/' + sys.argv[1], local_dir=sys.argv[2])" $ModelName $ModelDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path (Join-Path $ModelDir "config.json"))) { Fail "model download failed. Run the installer again to resume." }
    Ok "downloaded to qwen\models\$ModelName"
}

# ---------------------------------------------------------------- done
$cfg = Join-Path $App "config.ini"
if (Test-Path $cfg) {
    $c = [IO.File]::ReadAllText($cfg)
    if ($c -notmatch "(?m)^engine\s*=\s*qwen") { Write-Host "Note: config.ini does not use the Qwen voice yet - set  engine = qwen  under [voice]." -ForegroundColor Yellow }
}
Write-Host ""
Write-Host "Done! The Qwen voice is installed." -ForegroundColor Green
Write-Host "Next: start a session. (App not showing? Tick 'RaceCommentator' in Content Manager: Settings > Assetto Corsa > Python apps.)"
Write-Host "The first line comes about 15-50 seconds after the session starts, while the voice loads."
