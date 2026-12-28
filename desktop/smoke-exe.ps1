# Launch the frozen CardWatch.exe and require a clean exit.
# A windowed exe does not set $LASTEXITCODE reliably, so wait on the process.
param(
    [Parameter(Mandatory = $true)]
    [string]$Exe
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path $Exe)) {
    throw "CardWatch.exe was not built: $Exe"
}

$log = Join-Path $env:TEMP "CardWatch-crash.log"
if (Test-Path $log) {
    Remove-Item $log -Force
}

$proc = Start-Process -FilePath $Exe -ArgumentList "--selftest" -Wait -PassThru
if ($null -eq $proc.ExitCode -or $proc.ExitCode -ne 0) {
    if (Test-Path $log) {
        Write-Host "---- $log ----"
        Get-Content $log
    }
    throw "CardWatch.exe --selftest failed with exit code $($proc.ExitCode)"
}

Write-Host "CardWatch.exe --selftest exited 0"
