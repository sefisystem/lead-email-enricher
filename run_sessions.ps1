param(
    [Parameter(Mandatory = $true)][string]$InputCsv,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [int]$Sessions = 5,
    [int]$RestMinutes = 90,
    [string]$Python = "python"
)

# Runs enrich.py in N stable slices with a rest after each session.
# Each session resumes from the shared state file in OutDir.
$ErrorActionPreference = "Continue"
$project = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $project
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$outAbs = (Resolve-Path $OutDir).Path
$log = Join-Path $outAbs "orchestrator.log"

function Write-Log([string]$message) {
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $message
    Add-Content -Path $log -Value $line -Encoding UTF8
    Write-Output $line
}

Write-Log "START sessions=$Sessions rest=${RestMinutes}m input=$InputCsv out=$outAbs"
for ($k = 1; $k -le $Sessions; $k++) {
    $sessLog = Join-Path $outAbs ("session-{0}.log" -f $k)
    Write-Log "SESSION $k/$Sessions starting"
    $start = Get-Date
    & $Python enrich.py $InputCsv --out $outAbs --session "$k/$Sessions" *>> $sessLog
    $code = $LASTEXITCODE
    $mins = [math]::Round(((Get-Date) - $start).TotalMinutes, 1)
    if ($code -ne 0) {
        Write-Log "SESSION $k/$Sessions FAILED exit=$code after ${mins}m; stopping"
        exit $code
    }
    Write-Log "SESSION $k/$Sessions done in ${mins}m"
    if ($k -lt $Sessions) {
        Write-Log "SLEEP ${RestMinutes}m before session $($k + 1)/$Sessions"
        Start-Sleep -Seconds ($RestMinutes * 60)
    }
}
Write-Log "ALL SESSIONS DONE"
