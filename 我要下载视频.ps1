$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'Invoke-VideoIngestion.ps1')
exit $LASTEXITCODE
