Set-Location -LiteralPath $PSScriptRoot
$ErrorActionPreference = 'Stop'
python -m PyInstaller --noconfirm --windowed --onedir --add-data "factory.js;." --name FangguoBatch --workpath work/build0413 --specpath . --distpath dist-0.4.13 main.py
if ($LASTEXITCODE -ne 0) { throw 'Desktop build failed' }
