param(
    [string]$ModelPath,
    [string]$MmprojPath,
    [string]$Publisher = "Local",
    [string]$ModelName,
    [switch]$LoadAfterImport
)

$ErrorActionPreference = "Stop"

function Fail($Message) {
    Write-Host ""
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}

function Find-Lms {
    $cmd = Get-Command lms -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }

    $candidates = @(
        "$env:USERPROFILE\.lmstudio\bin\lms.exe",
        "$env:LOCALAPPDATA\Programs\LM Studio\resources\app\.webpack\bin\lms.exe",
        "$env:LOCALAPPDATA\Programs\LM Studio\LM Studio.exe"
    )

    foreach ($c in $candidates) {
        if (Test-Path $c) {
            if ($c -like "*lms.exe") { return $c }
        }
    }

    return $null
}

function Pick-File([string]$Title, [string]$Filter) {
    Add-Type -AssemblyName System.Windows.Forms
    $dlg = New-Object System.Windows.Forms.OpenFileDialog
    $dlg.Title = $Title
    $dlg.Filter = $Filter
    $dlg.Multiselect = $false
    if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
        return $dlg.FileName
    }
    return $null
}

Write-Host "============================================================"
Write-Host "            LM STUDIO MODEL SIDELOADER"
Write-Host "============================================================"
Write-Host ""

$lms = Find-Lms
if (-not $lms) {
    Fail "LM Studio CLI 'lms' was not found. Launch LM Studio once, then rerun this sideloader."
}

if (-not $ModelPath) {
    $ModelPath = Pick-File "Select the main GGUF model file" "GGUF model (*.gguf)|*.gguf|All files (*.*)|*.*"
}
if (-not $ModelPath) { Fail "No model file selected." }

$ModelPath = (Resolve-Path $ModelPath).Path
if (-not (Test-Path $ModelPath)) { Fail "Model file not found: $ModelPath" }

$modelFile = Get-Item $ModelPath
if ($modelFile.Extension.ToLowerInvariant() -ne ".gguf") {
    Fail "Selected main model is not a .gguf file."
}

if (-not $ModelName) {
    $defaultName = [System.IO.Path]::GetFileNameWithoutExtension($ModelPath)
    $entered = Read-Host "Model name for LM Studio [$defaultName]"
    if ([string]::IsNullOrWhiteSpace($entered)) {
        $ModelName = $defaultName
    } else {
        $ModelName = $entered.Trim()
    }
}

$enteredPublisher = Read-Host "Publisher/creator [$Publisher]"
if (-not [string]::IsNullOrWhiteSpace($enteredPublisher)) {
    $Publisher = $enteredPublisher.Trim()
}

# Detect likely mmproj beside model.
if (-not $MmprojPath) {
    $nearby = Get-ChildItem -LiteralPath $modelFile.DirectoryName -Filter "mmproj*.gguf" -File -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($nearby) {
        $use = Read-Host "Found vision projector '$($nearby.Name)'. Attach it? [Y/n]"
        if ($use -notmatch '^[Nn]') {
            $MmprojPath = $nearby.FullName
        }
    } else {
        $want = Read-Host "No mmproj file detected. Select one manually? [y/N]"
        if ($want -match '^[Yy]') {
            $MmprojPath = Pick-File "Select mmproj GGUF" "GGUF projector (*.gguf)|*.gguf|All files (*.*)|*.*"
        }
    }
}

if ($MmprojPath) {
    $MmprojPath = (Resolve-Path $MmprojPath).Path
}

Write-Host ""
Write-Host "Main model:"
Write-Host "  $ModelPath"
Write-Host "Publisher:"
Write-Host "  $Publisher"
Write-Host "Model name:"
Write-Host "  $ModelName"
if ($MmprojPath) {
    Write-Host "Vision projector:"
    Write-Host "  $MmprojPath"
} else {
    Write-Host "Vision projector:"
    Write-Host "  none"
}

Write-Host ""
Write-Host "Importing by symbolic link. The original GGUF will remain in place."
Write-Host ""

# Try direct non-interactive import first. Some lms versions may still ask for metadata.
# We pass publisher/model when supported; if CLI rejects those options, fall back to guided import.
$importSucceeded = $false

try {
    & $lms import $ModelPath --symbolic-link --publisher $Publisher --model-name $ModelName
    if ($LASTEXITCODE -eq 0) { $importSucceeded = $true }
} catch {}

if (-not $importSucceeded) {
    Write-Host ""
    Write-Host "Your LM Studio CLI does not accept non-interactive metadata flags."
    Write-Host "Starting LM Studio's interactive symbolic-link import."
    Write-Host "When prompted:"
    Write-Host "  Creator/Publisher: $Publisher"
    Write-Host "  Model name:        $ModelName"
    Write-Host ""
    & $lms import $ModelPath --symbolic-link
    if ($LASTEXITCODE -ne 0) { Fail "LM Studio model import failed." }
}

# Locate the link LM Studio created by finding symlinks resolving to the model path.
$modelsRoot = Join-Path $env:USERPROFILE ".lmstudio\models"
if (-not (Test-Path $modelsRoot)) {
    Fail "LM Studio model directory was not found after import: $modelsRoot"
}

$targetResolved = (Resolve-Path $ModelPath).Path
$link = Get-ChildItem -LiteralPath $modelsRoot -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object {
        try {
            if ($_.LinkType -eq "SymbolicLink") {
                $resolved = (Resolve-Path $_.FullName).Path
                return $resolved -eq $targetResolved
            }
        } catch {}
        return $false
    } | Select-Object -First 1

if (-not $link) {
    Write-Host ""
    Write-Host "WARNING: Model import appears complete, but the symbolic link path could not be auto-detected."
    Write-Host "Run 'lms ls' to verify the model. If using vision, place/link the mmproj beside the imported GGUF link."
} else {
    Write-Host ""
    Write-Host "LM Studio symbolic link:"
    Write-Host "  $($link.FullName)"

    if ($MmprojPath) {
        $mmName = Split-Path $MmprojPath -Leaf
        $mmDest = Join-Path $link.DirectoryName $mmName

        if (Test-Path $mmDest) {
            Write-Host "Vision projector link already exists:"
            Write-Host "  $mmDest"
        } else {
            New-Item -ItemType SymbolicLink -Path $mmDest -Target $MmprojPath | Out-Null
            Write-Host "Vision projector linked:"
            Write-Host "  $mmDest"
        }
    }
}

Write-Host ""
Write-Host "Verifying LM Studio registry..."
& $lms ls

if ($LoadAfterImport) {
    Write-Host ""
    Write-Host "Attempting to load the model..."
    & $lms load $ModelName --gpu max --context-length 32768
}

Write-Host ""
Write-Host "============================================================"
Write-Host "                    SIDELOAD COMPLETE"
Write-Host "============================================================"
Write-Host ""
Write-Host "Next:"
Write-Host "  1. Open LM Studio."
Write-Host "  2. Select the newly imported local model."
Write-Host "  3. If it is a vision model and an mmproj was linked, image input should appear."
Write-Host "  4. Load with your preferred GPU/context settings."
exit 0
