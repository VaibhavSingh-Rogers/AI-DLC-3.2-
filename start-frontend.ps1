$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot 'frontend')
node scripts/install-if-needed.cjs
if ($LASTEXITCODE -ne 0) { throw 'npm install failed' }
npm start
