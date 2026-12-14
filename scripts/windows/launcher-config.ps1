function Resolve-AutoDubVieNeuConfig {
    param(
        [string]$PythonArgument,
        [string]$CacheArgument,
        [string]$ConfigPath = (Join-Path $env:LOCALAPPDATA "AutoDub-Local\launcher-settings.json")
    )

    $pythonEnv = [Environment]::GetEnvironmentVariable("AUTODUB_VIENEU_PYTHON", "Process")
    $cacheEnv = [Environment]::GetEnvironmentVariable("AUTODUB_VIENEU_CACHE", "Process")
    $python = $null
    $cache = $null
    $source = "none"

    if ($PythonArgument -or $CacheArgument) {
        if (-not $PythonArgument -or -not $CacheArgument) { throw "Cần truyền đồng thời -VieNeuPython và -VieNeuCache." }
        $python, $cache, $source = $PythonArgument, $CacheArgument, "cli"
    }
    elseif ($pythonEnv -or $cacheEnv) {
        if (-not $pythonEnv -or -not $cacheEnv) { throw "AUTODUB_VIENEU_PYTHON và AUTODUB_VIENEU_CACHE phải được cấu hình cùng nhau." }
        $python, $cache, $source = $pythonEnv, $cacheEnv, "environment"
    }
    elseif (Test-Path -LiteralPath $ConfigPath -PathType Leaf) {
        try {
            $saved = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $python, $cache, $source = [string]$saved.vieneu_python, [string]$saved.vieneu_cache, "saved"
        }
        catch { throw "Cấu hình VieNeu local không đọc được. Truyền lại -VieNeuPython và -VieNeuCache để tạo cấu hình mới." }
    }

    if ($source -eq "none") { return @{ Configured = $false; Python = $null; Cache = $null; Source = "none" } }
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "VieNeu Python không tồn tại: $python" }
    if (-not (Test-Path -LiteralPath $cache -PathType Container)) { throw "VieNeu model cache không tồn tại hoặc không phải thư mục: $cache" }
    $versionText = (& $python --version 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $versionText -notmatch '^Python 3\.12\.') { throw "VieNeu cần Python 3.12 đã cài dependencies. Đã nhận: $versionText" }

    if ($source -eq "cli") {
        $parent = Split-Path -Parent $ConfigPath
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
        $temporary = "$ConfigPath.$([guid]::NewGuid().ToString('N')).tmp"
        $payload = @{ schema_version = 1; vieneu_python = $python; vieneu_cache = $cache } | ConvertTo-Json -Compress
        try {
            [System.IO.File]::WriteAllText($temporary, $payload, [System.Text.UTF8Encoding]::new($false))
            Move-Item -LiteralPath $temporary -Destination $ConfigPath -Force
        }
        finally { Remove-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue }
    }

    return @{ Configured = $true; Python = $python; Cache = $cache; Source = $source }
}
