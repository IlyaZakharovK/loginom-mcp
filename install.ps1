$ErrorActionPreference = 'Stop'
$runtimeDir = Join-Path $env:LOCALAPPDATA 'LoginomMCP\venv'
$interpreter = Join-Path $runtimeDir 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $interpreter)) {
    & python -m venv $runtimeDir
    if ($LASTEXITCODE -ne 0) { throw 'python -m venv failed' }
}
& $interpreter -m pip install -r (Join-Path $PSScriptRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
& codex mcp add loginom -- $interpreter -B -X utf8 (Join-Path $PSScriptRoot 'server.py')
if ($LASTEXITCODE -ne 0) { throw 'codex mcp add failed' }
& codex mcp get loginom
