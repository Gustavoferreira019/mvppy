$ErrorActionPreference = 'Stop'

# Uso: .\scripts\build-release.ps1 --name alpha-0.4.0 [--cameras 4] [--skip-tests] [--verbose]
# No GitHub Actions, chame direto: python scripts/build_release.py --name <versão>
$name = $null
$options = @()
for ($i = 0; $i -lt $args.Count; $i++) {
    if ($args[$i] -eq '--name' -or $args[$i] -eq '-Name') {
        if ($i + 1 -ge $args.Count) { break }
        $name = $args[$i + 1]
        $i++
    }
    elseif ($args[$i] -eq '--cameras' -or $args[$i] -eq '-Cameras') {
        if ($i + 1 -ge $args.Count) { throw 'Informe o número de câmeras depois de --cameras.' }
        $options += @('--cameras', $args[$i + 1])
        $i++
    }
    elseif ($args[$i] -in @('--skip-tests', '--verbose')) {
        $options += $args[$i]
    }
    else {
        throw "Opção desconhecida: $($args[$i])"
    }
}
if (-not $name) {
    throw 'O parâmetro --name é obrigatório. Uso: .\scripts\build-release.ps1 --name alpha-0.4.0 [--cameras 4] [--skip-tests] [--verbose]'
}

$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root 'venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "Ambiente virtual não encontrado em $python." }

& $python (Join-Path $PSScriptRoot 'build_release.py') --name $name @options
if ($LASTEXITCODE -ne 0) { throw "A criação da build falhou (código $LASTEXITCODE)." }
