[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('Web', 'Worker', 'Check')][string]$Service,
    [ValidateRange(1024, 65535)][int]$Port = 8010
)

. (Join-Path $PSScriptRoot 'Common.ps1')
Assert-WindowsHost
$project = Get-ProjectRoot
$python = Join-Path $project '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw 'Run scripts/windows/Setup.ps1 first.'
}
Push-Location $project
try {
    Invoke-Checked -Program $python -Arguments @('scripts/windows/runtime_manifest.py', '--check', 'deploy/windows/reports/runtime-manifest.json', '--service', $Service)
    if ($Service -eq 'Web') {
        Write-Host "Console: http://127.0.0.1:$Port/console/ (Ctrl+C stops only this web process)"
        Invoke-Checked -Program $python -Arguments @('-m', 'uvicorn', 'config.asgi:application', '--host', '127.0.0.1', '--port', "$Port")
    } elseif ($Service -eq 'Worker') {
        Invoke-Checked -Program $python -Arguments @('manage.py', 'runworker')
    } else {
        Invoke-Checked -Program $python -Arguments @('manage.py', 'check')
    }
} finally { Pop-Location }
