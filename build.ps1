Set-Location -LiteralPath $PSScriptRoot
$ErrorActionPreference = 'Stop'
$version = python -c "from app_version import VERSION; print(VERSION)"
if ($LASTEXITCODE -ne 0 -or $version -notmatch '^\d+\.\d+\.\d+$') { throw 'Invalid desktop version' }
python -m PyInstaller --noconfirm --windowed --onedir --add-data "factory.js;." --add-data "factory_lookup.js;." --name FangguoBatch --workpath "work/build-$version" --specpath . --distpath "dist-$version" main.py
if ($LASTEXITCODE -ne 0) { throw 'Desktop build failed' }
