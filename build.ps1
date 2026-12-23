Set-Location -LiteralPath $PSScriptRoot
$ErrorActionPreference = 'Stop'
python -m PyInstaller --noconfirm --windowed --onedir --add-data "factory.js;." --name FangguoBatch --workpath work/build048 --specpath . --distpath dist-0.4.8 main.py
if ($LASTEXITCODE -ne 0) { throw 'Desktop build failed' }
