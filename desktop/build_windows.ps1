# Build CardWatch.exe on Windows. Run from anywhere:
#   powershell -ExecutionPolicy Bypass -File desktop\build_windows.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller

$tess = "C:\Program Files\Tesseract-OCR"
if (-not (Test-Path "$tess\tesseract.exe")) {
    choco install tesseract -y
}
if (Test-Path "$tess\tesseract.exe") {
    $env:TESSERACT_DIR = $tess
    $env:TESSERACT_CMD = "$tess\tesseract.exe"
}

$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw "desktop tests failed" }
python -m cardwatch --self-check
if ($LASTEXITCODE -ne 0) { throw "self-check failed" }
pyinstaller --noconfirm --clean CardWatch.spec
& "$PSScriptRoot\smoke-exe.ps1" -Exe "$PSScriptRoot\dist\CardWatch.exe"
Write-Host "Built $PSScriptRoot\dist\CardWatch.exe"
