$ErrorActionPreference = 'Stop'

$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root 'venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $python)) {
    throw "Ambiente virtual não encontrado em $python. Execute a instalação descrita no README.md."
}

& $python (Join-Path $PSScriptRoot 'run_dev.py')
exit $LASTEXITCODE
