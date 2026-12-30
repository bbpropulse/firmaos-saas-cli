@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Executar por duplo clique ou no terminal. Instala somente para o usuario atual.
rem As linhas entre aspas formam um unico comando do Windows PowerShell 5.1.
set "ERRORLEVEL="
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$ProgressPreference = 'SilentlyContinue';" ^
  "$version = '1.5.0';" ^
  "$wheelHash = 'b35e5c6723d0159fd7b4837622056641500d5932aae2c0231343e74871e9a9ef';" ^
  "$uvVersion = '0.14.0';" ^
  "$work = $null;" ^
  "function Download-Checked($url, $file, $expected) {" ^
  "  Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $file -TimeoutSec 180;" ^
  "  $sha = [Security.Cryptography.SHA256]::Create();" ^
  "  $stream = [IO.File]::OpenRead($file);" ^
  "  try { $actual = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '') }" ^
  "  finally { $stream.Dispose(); $sha.Dispose() }" ^
  "  if ($actual -ne $expected) {" ^
  "    throw ('Falha de integridade SHA-256 em ' + [IO.Path]::GetFileName($file) + '. Baixe novamente pelo GitHub oficial.');" ^
  "  }" ^
  "}" ^
  "try {" ^
  "  Write-Host ('FirmaOS CLI ' + $version + ' para Windows');" ^
  "  $arch = $env:PROCESSOR_ARCHITEW6432; if (!$arch) { $arch = $env:PROCESSOR_ARCHITECTURE }" ^
  "  switch ($arch) {" ^
  "    'AMD64' { $target = 'x86_64'; $uvHash = '4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f' }" ^
  "    'ARM64' { $target = 'aarch64'; $uvHash = '8499027486706f43a068b484e8ff22cc2eafe84d9207da46de848832544ff404' }" ^
  "    default { throw 'Este instalador requer Windows x64 ou ARM64.' }" ^
  "  }" ^
  "  [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12;" ^
  "  $originalEncoding = [Console]::OutputEncoding;" ^
  "  [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false);" ^
  "  $packages = Join-Path $env:LOCALAPPDATA 'FirmaOS\CLI\packages';" ^
  "  [void][IO.Directory]::CreateDirectory($packages);" ^
  "  $work = Join-Path $packages ([Guid]::NewGuid().ToString('N'));" ^
  "  [void][IO.Directory]::CreateDirectory($work);" ^
  "  Write-Host '[1/3] Baixando o FirmaOS CLI do GitHub e conferindo o arquivo...';" ^
  "  $name = 'firmaos_saas_cli-' + $version + '-py3-none-any.whl';" ^
  "  $wheel = Join-Path $packages $name;" ^
  "  $download = Join-Path $work $name;" ^
  "  Download-Checked ('https://github.com/bbpropulse/firmaos-saas-cli/releases/download/v' + $version + '/' + $name) $download $wheelHash;" ^
  "  [IO.File]::Copy($download, $wheel, $true);" ^
  "  Write-Host '[2/3] Preparando o uv e o Python 3.13...';" ^
  "  $uv = (Get-Command -Name uv.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source;" ^
  "  if (!$uv) {" ^
  "    $zip = Join-Path $work 'uv.zip';" ^
  "    Download-Checked ('https://github.com/astral-sh/uv/releases/download/' + $uvVersion + '/uv-' + $target + '-pc-windows-msvc.zip') $zip $uvHash;" ^
  "    Add-Type -AssemblyName System.IO.Compression.FileSystem;" ^
  "    [IO.Compression.ZipFile]::ExtractToDirectory($zip, (Join-Path $work 'uv'));" ^
  "    $uv = Join-Path $work 'uv\uv.exe';" ^
  "  }" ^
  "  Write-Host '[3/3] Instalando o CLI em um ambiente isolado...';" ^
  "  & $uv tool install --no-config --managed-python --python 3.13 --no-build $wheel;" ^
  "  if ($LASTEXITCODE -ne 0) { throw 'Falha ao instalar o CLI. Confira a rede e feche outras janelas do FirmaOS CLI antes de repetir.' }" ^
  "  $bin = & $uv tool dir --bin --no-config;" ^
  "  if ($LASTEXITCODE -ne 0 -or !$bin) { throw 'O uv nao informou a pasta do CLI.' }" ^
  "  $cli = Join-Path $bin 'firmaos.exe';" ^
  "  $installed = & $cli --version;" ^
  "  if ($LASTEXITCODE -ne 0 -or $installed -ne ('firmaos-saas-cli, version ' + $version)) { throw 'Nao foi possivel confirmar a versao instalada.' }" ^
  "  & $uv tool update-shell --no-config;" ^
  "  if ($LASTEXITCODE -ne 0) { throw ('Adicione esta pasta ao PATH do usuario e abra outro terminal: ' + $bin) }" ^
  "  Write-Host ('FirmaOS CLI ' + $version + ' instalado em ' + $cli);" ^
  "  Write-Host 'Abra um novo PowerShell e execute firmaos login para entrar pelo navegador.';" ^
  "} catch {" ^
  "  Write-Host ('Erro: ' + $_.Exception.Message) -ForegroundColor Red;" ^
  "  exit 1;" ^
  "} finally {" ^
  "  if ($work) { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue }" ^
  "  if ($originalEncoding) { [Console]::OutputEncoding = $originalEncoding }" ^
  "}"
set "result=%ERRORLEVEL%"
if not defined CI pause
exit /b %result%
