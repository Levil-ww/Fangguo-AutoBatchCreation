Set-Location -LiteralPath $PSScriptRoot
$ErrorActionPreference = 'Stop'
$version = python -c "from app_version import VERSION; print(VERSION)"
if ($LASTEXITCODE -ne 0 -or $version -notmatch '^\d+\.\d+\.\d+$') { throw 'Invalid desktop version' }
python -m PyInstaller --noconfirm --workpath "work/build-$version" --distpath "dist-$version" FangguoBatch.spec
if ($LASTEXITCODE -ne 0) { throw 'Desktop build failed' }
