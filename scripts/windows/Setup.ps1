[CmdletBinding()]
param(
    [switch]$SkipInfrastructure,
    [switch]$SkipFrontend
)

. (Join-Path $PSScriptRoot 'Common.ps1')
Assert-WindowsHost
$project = Get-ProjectRoot
foreach ($program in @('uv', 'git')) {
    if (-not (Get-Command $program -ErrorAction SilentlyContinue)) {
        throw "Install $program and open a new PowerShell terminal. See docs/windows-11.md."
    }
}
if (-not $SkipInfrastructure -and -not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Install and start Docker Desktop with Linux containers, or use -SkipInfrastructure with an existing PostgreSQL/Redis configuration.'
}
if (-not $SkipFrontend -and -not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw 'Install Node.js 24 with npm before building the console.'
}

Push-Location $project
try {
    $envFile = Join-Path $project '.env'
    if (-not (Test-Path -LiteralPath $envFile)) {
        $databasePassword = New-RandomHex
        $djangoSecret = New-RandomHex
        $contents = @"
# Generated for local Windows development only. Do not commit this file.
DJANGO_SETTINGS_MODULE=config.settings.dev_postgres
WINDOWS_POSTGRES_PASSWORD=$databasePassword
DATABASE_URL=postgresql://agents_windows:$databasePassword@127.0.0.1:55434/agents_windows
SECRET_KEY=$djangoSecret
REDIS_URL=redis://127.0.0.1:56380/0
ALLOWED_HOSTS=["localhost","127.0.0.1"]
CORS_ALLOWED_ORIGINS=["http://localhost:8010","http://127.0.0.1:8010"]
LLM_ALLOWED_BASE_URLS=["http://127.0.0.1:11436/v1"]
LLM_RUNTIME_SECRETS={}
DEMO_TRIAGE_ENABLED=false
SIDE_EFFECTS_ENABLED=false
BILLING_ENABLED=false
"@
        # CreateNew refuses an existing file even if another setup raced us.
        $stream = [IO.File]::Open($envFile, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        $writer = [IO.StreamWriter]::new($stream, [Text.UTF8Encoding]::new($false))
        try { $writer.Write($contents) } finally { $writer.Dispose() }
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
        Invoke-Checked -Program 'icacls.exe' -Arguments @($envFile, '/inheritance:r', '/grant:r', "${identity}:(R,W)")
        Write-Host 'Created a protected local .env. Existing environments are never overwritten.'
    } else {
        Write-Host 'Existing .env preserved. Verify its database and runtime endpoints before proceeding.'
    }
    Invoke-Checked -Program 'uv' -Arguments @('python', 'install', '3.12')
    Invoke-Checked -Program 'uv' -Arguments @('sync', '--frozen', '--extra', 'dev', '--python', '3.12')
    if (-not $SkipFrontend) {
        Push-Location (Join-Path $project 'frontend')
        try {
            Invoke-Checked -Program 'npm.cmd' -Arguments @('ci')
            Invoke-Checked -Program 'npm.cmd' -Arguments @('run', 'build')
        } finally { Pop-Location }
    }
    if (-not $SkipInfrastructure) {
        Invoke-Checked -Program 'docker' -Arguments @('compose', '--env-file', $envFile, '-f', 'deploy/windows/compose.yaml', 'up', '-d', '--wait')
    }
    $python = Join-Path $project '.venv/Scripts/python.exe'
    Invoke-Checked -Program $python -Arguments @('manage.py', 'check')
    Invoke-Checked -Program $python -Arguments @('manage.py', 'migrate', '--noinput')
    Invoke-Checked -Program $python -Arguments @('manage.py', 'collectstatic', '--noinput')
    Invoke-Checked -Program $python -Arguments @('scripts/windows/runtime_manifest.py', '--write', 'deploy/windows/reports/runtime-manifest.json')
    Write-Host 'Setup complete. Create your Django user, then start Web and Worker in separate terminals.'
} finally { Pop-Location }
