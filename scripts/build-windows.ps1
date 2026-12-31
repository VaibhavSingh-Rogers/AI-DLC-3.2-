param(
    [string]$Python = (Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe'),
    [string]$InnoSetup = ''
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

& $Python -m PyInstaller --version
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller is missing from the selected Python environment.' }
& $Python -c "import fastapi, uvicorn, copilot, psycopg"
if ($LASTEXITCODE -ne 0) { throw 'Install the backend dependencies, including requirements-postgres.txt.' }

Push-Location (Join-Path $root 'frontend')
try {
    & npm run build
    if ($LASTEXITCODE -ne 0) { throw 'Angular production build failed.' }
} finally {
    Pop-Location
}

& $Python -m PyInstaller --noconfirm 'packaging\windows\ai-dlc.spec'
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller packaging failed.' }

if (-not $InnoSetup) {
    $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($command) { $InnoSetup = $command.Source }
}
if ($InnoSetup) {
    & $InnoSetup 'packaging\windows\installer.iss'
    if ($LASTEXITCODE -ne 0) { throw 'Inno Setup installer compilation failed.' }
    Write-Host "Installer: $root\dist\installer\AI-DLC-Setup.exe"
} else {
    Write-Warning 'Inno Setup compiler not found. The portable application folder was built, but no installer was created.'
}
Write-Host "Application: $root\dist\AI-DLC\AI-DLC.exe"
