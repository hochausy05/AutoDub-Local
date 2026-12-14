param(
    [ValidateSet("WriteAndTest", "ReadOnly")][string]$Mode = "WriteAndTest",
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][string]$PythonPath,
    [Parameter(Mandatory)][string]$CachePath
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "launcher-config.ps1")

if ($Mode -eq "ReadOnly") {
    $loaded = Resolve-AutoDubVieNeuConfig -ConfigPath $ConfigPath
    if (-not $loaded.Configured -or $loaded.Source -ne "saved" -or $loaded.Python -ne $PythonPath -or $loaded.Cache -ne $CachePath) {
        throw "Fresh PowerShell process did not reload the saved VieNeu paths."
    }
    exit 0
}

$parseErrors = $null
[System.Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot "dev.ps1"), [ref]$null, [ref]$parseErrors) | Out-Null
if ($parseErrors.Count) { throw ($parseErrors | Out-String) }
[System.Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot "launcher-config.ps1"), [ref]$null, [ref]$parseErrors) | Out-Null
if ($parseErrors.Count) { throw ($parseErrors | Out-String) }

$testCache = Join-Path (Split-Path -Parent $ConfigPath) "cache with 空格"
New-Item -ItemType Directory -Path $testCache -Force | Out-Null
$oldPython = [Environment]::GetEnvironmentVariable("AUTODUB_VIENEU_PYTHON", "Process")
$oldCache = [Environment]::GetEnvironmentVariable("AUTODUB_VIENEU_CACHE", "Process")
[Environment]::SetEnvironmentVariable("AUTODUB_VIENEU_PYTHON", (Join-Path $env:TEMP "invalid-python.exe"), "Process")
[Environment]::SetEnvironmentVariable("AUTODUB_VIENEU_CACHE", (Join-Path $env:TEMP "invalid-cache"), "Process")
$saved = Resolve-AutoDubVieNeuConfig -PythonArgument $PythonPath -CacheArgument $testCache -ConfigPath $ConfigPath
if (-not $saved.Configured -or $saved.Source -ne "cli") { throw "Valid CLI paths were not accepted." }
$before = (Get-FileHash -LiteralPath $ConfigPath -Algorithm SHA256).Hash
try {
    Resolve-AutoDubVieNeuConfig -PythonArgument (Join-Path $env:TEMP "missing-vieneu-python.exe") `
        -CacheArgument (Join-Path $env:TEMP "missing-vieneu-cache") -ConfigPath $ConfigPath | Out-Null
    throw "Invalid CLI paths were accepted."
}
catch {
    if ($_.Exception.Message -eq "Invalid CLI paths were accepted.") { throw }
}
$after = (Get-FileHash -LiteralPath $ConfigPath -Algorithm SHA256).Hash
if ($before -ne $after) { throw "Invalid CLI paths overwrote valid saved settings." }

[Environment]::SetEnvironmentVariable("AUTODUB_VIENEU_PYTHON", $PythonPath, "Process")
[Environment]::SetEnvironmentVariable("AUTODUB_VIENEU_CACHE", $CachePath, "Process")
$environment = Resolve-AutoDubVieNeuConfig -ConfigPath $ConfigPath
if ($environment.Source -ne "environment" -or $environment.Cache -ne $CachePath) { throw "Environment variables did not take precedence over saved settings." }
[Environment]::SetEnvironmentVariable("AUTODUB_VIENEU_PYTHON", $null, "Process")
[Environment]::SetEnvironmentVariable("AUTODUB_VIENEU_CACHE", $null, "Process")

& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $PSCommandPath -Mode ReadOnly `
    -ConfigPath $ConfigPath -PythonPath $PythonPath -CachePath $testCache
if ($LASTEXITCODE -ne 0) { throw "Fresh PowerShell process failed to reload the saved configuration ($LASTEXITCODE)." }
[Environment]::SetEnvironmentVariable("AUTODUB_VIENEU_PYTHON", $oldPython, "Process")
[Environment]::SetEnvironmentVariable("AUTODUB_VIENEU_CACHE", $oldCache, "Process")
Write-Output "Launcher config save, validation, invalid-overwrite guard, parser and fresh-process reload: PASS"
