<#
.SYNOPSIS
  빠진 BGE-M3 쪽 벡터를 채운 뒤 연구보고서 검색 서버를 띄운다.

.DESCRIPTION
  값은 인자 > 설정 파일(-Config, 기본: 이 폴더의 start-server.psd1) > 기본값 순서로 정한다.
  예시 설정: start-server.example.psd1 (복사해서 start-server.psd1로 쓴다. 이 파일은 저장소에 올리지 않는다).

  1) python -m research_harness --db <카탈로그> dense-fill   (등록된 모든 문서의 빠진 쪽 벡터만 만든다)
  2) python -m research_harness.web ...                      (서버. 시작 줄에 검색 방식이 나온다)

  모델 폴더나 모델 라이브러리가 없으면 1)은 경고만 내고 건너뛰며, 서버는 단어 검색으로 뜬다.
  모델 위치를 주지 않으면 서버와 채우기 모두 RH_DENSE_MODEL, 없으면 <제품>/models/bge-m3를 본다.
  캐시는 RH_DENSE_CACHE, 없으면 <카탈로그>.dense.sqlite3. 내려받기나 외부 연결은 하지 않는다(HF 오프라인 변수).

.EXAMPLE
  .\scripts\Start-ResearchHarness.ps1 -Python D:\env\python.exe -Catalog D:\data\catalog.sqlite3 -Approved D:\data\approved.json -Principal corpus-dev-reader

.EXAMPLE
  # 승인 목록 없이: 화면에서 올린 PDF·PPTX·DOCX를 <카탈로그 폴더>\uploads에 두고 등록한다(-UploadDir로 바꿈)
  .\scripts\Start-ResearchHarness.ps1 -Python D:\env\python.exe -Catalog D:\data\catalog.sqlite3 -Principal me

.EXAMPLE
  # 제품 venv에 모델 라이브러리가 없을 때: 모델 라이브러리가 있는 Python + 제품 venv site-packages
  .\scripts\Start-ResearchHarness.ps1 -Python D:\bge-venv\Scripts\python.exe -ProductSite D:\product-venv\Lib\site-packages -Catalog ... -Approved ... -Principal ...
#>
[CmdletBinding()]
param(
    [string]$Config,
    [string]$Python,
    [string]$Catalog,
    [string]$Approved,
    [string]$UploadDir,
    [string]$Principal,
    [string]$Collection,
    [int]$Port,
    [string]$Model,
    [string]$Cache,
    [string]$Device,
    [string]$FillDevice,
    [string]$ProductSite,
    [string]$UiDir,
    [string]$Events,
    [switch]$NoDense,
    [switch]$SkipFill,
    [string]$ReaderProvider,
    [string]$ReaderModelId,
    [string]$ReaderEffort,
    [int]$ReaderRequestTokens,
    [int]$ReaderTotalTokens,
    [switch]$SkipPictureMeasure,
    [ValidateSet('Auto','Ask','On','Off')][string]$Embeddings = 'Auto'
)
$ErrorActionPreference = 'Stop'
$Product = Split-Path -Parent $PSScriptRoot
if (-not $Config) { $Config = Join-Path $PSScriptRoot 'start-server.psd1' }
$Settings = @{}
if (Test-Path -LiteralPath $Config) { $Settings = Import-PowerShellDataFile -LiteralPath $Config }

function Get-Setting([string]$Name, $Value, $Default = $null) {
    if ($Value) { return $Value }
    if ($Settings.ContainsKey($Name) -and $Settings[$Name]) { return $Settings[$Name] }
    return $Default
}

$Python = Get-Setting 'Python' $Python
$Catalog = Get-Setting 'Catalog' $Catalog
$Approved = Get-Setting 'Approved' $Approved
$UploadDir = Get-Setting 'UploadDir' $UploadDir
$Principal = Get-Setting 'Principal' $Principal
$Collection = Get-Setting 'Collection' $Collection 'domain'
$Port = Get-Setting 'Port' $Port 8765
$Model = Get-Setting 'Model' $Model
$Cache = Get-Setting 'Cache' $Cache
$Device = Get-Setting 'Device' $Device
$FillDevice = Get-Setting 'FillDevice' $FillDevice $Device
$ProductSite = Get-Setting 'ProductSite' $ProductSite
$UiDir = Get-Setting 'UiDir' $UiDir
$Events = Get-Setting 'Events' $Events
$Off = $NoDense.IsPresent -or ($Settings['NoDense'] -eq $true)
$Skip = $SkipFill.IsPresent -or ($Settings['SkipFill'] -eq $true)
$ReaderProvider = Get-Setting 'ReaderProvider' $ReaderProvider
$ReaderModelId = Get-Setting 'ReaderModelId' $ReaderModelId
$ReaderEffort = Get-Setting 'ReaderEffort' $ReaderEffort
$ReaderRequestTokens = Get-Setting 'ReaderRequestTokens' $ReaderRequestTokens 0
$ReaderTotalTokens = Get-Setting 'ReaderTotalTokens' $ReaderTotalTokens 0
$SkipMeasure = $SkipPictureMeasure.IsPresent -or ($Settings['SkipPictureMeasure'] -eq $true)

foreach ($required in 'Python', 'Catalog', 'Principal') {
    if (-not (Get-Variable $required -ValueOnly)) { throw "$required 값이 없습니다 (인자나 $Config)." }
}

if ($NoDense -and !$env:RH_KURE_MODEL -and $Embeddings -eq 'Auto') { $Embeddings = 'Off' }
if (!$UiDir -and $Embeddings -eq 'Ask') { $UiDir = Join-Path $Product 'ui' }
if ($Embeddings -eq 'Off') { $Off = $true }
if ($Embeddings -eq 'On' -and !$env:RH_KURE_MODEL) { $Off = $false }
$previousDense = $env:RH_DENSE
$previousKure = $env:RH_KURE_MODEL
$previousGraph = $env:RH_KURE_OPENVINO_MODEL
$previousAutoindex = $env:RH_KURE_AUTOINDEX
$previousTelemetry = $env:OPENVINO_TELEMETRY_DISABLED
$previousPythonPath = $env:PYTHONPATH
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
if ($Off) { $env:RH_DENSE = 'off' }
elseif ($Embeddings -eq 'On') { $env:RH_DENSE = 'on' }

function Invoke-Product([string]$Module, [string[]]$Arguments) {
    if ($ProductSite) {
        $launcher = Join-Path $Product 'scripts\with_product_site.py'
        & $Python -X utf8 -B $launcher $ProductSite -m $Module @Arguments
    } else {
        & $Python -X utf8 -B -m $Module @Arguments
    }
}

Push-Location $Product
try {
    # The local website uses the same CPU profile as deploy/start-chat.ps1.
    # Explicit dense configurations and non-UI batch commands keep their existing behavior.
    if ($UiDir -and !$Off -and !$Model -and !$Cache -and !$Device -and !$previousKure -and !$env:RH_DENSE_MODEL) {
        . (Join-Path $Product 'deploy\local-kure.ps1')
        $localKure = Get-AkashaLocalKure -Root $Product
        if ($localKure) {
            $env:RH_KURE_MODEL = $localKure.Model
            $env:RH_KURE_OPENVINO_MODEL = $localKure.Graph
            $env:RH_KURE_AUTOINDEX = 'on'
            $env:OPENVINO_TELEMETRY_DISABLED = '1'
            $env:PYTHONPATH = (($localKure.Packages + @($previousPythonPath)) | Where-Object { $_ }) -join [IO.Path]::PathSeparator
            Write-Host 'Embedding profile: KURE-Sparse-nano (OpenVINO CPU documents and queries)'
        }
    }
    if ($env:RH_KURE_MODEL) {
        $Off = $true
        $env:RH_DENSE = 'off'
    }
    # A first start has no catalog yet (the server makes it): there is nothing to fill or measure, and the
    # commands below refuse a catalog path that does not exist (2026-12-08).
    $HasCatalog = Test-Path -LiteralPath $Catalog -PathType Leaf
    if (-not $Off -and -not $Skip -and $HasCatalog -and (!$UiDir -or $Embeddings -eq 'On')) {
        $fill = @('--db', $Catalog)
        if ($Events) { $fill += @('--events', $Events) }
        $fill += 'dense-fill'
        if ($Model) { $fill += @('--model', $Model) }
        if ($Cache) { $fill += @('--cache', $Cache) }
        if ($FillDevice) { $fill += @('--device', $FillDevice) }
        Write-Host "벡터 채우기: $Catalog"
        $started = Get-Date
        Invoke-Product 'research_harness' $fill
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "벡터 채우기를 하지 못했습니다(위 오류 코드). 서버는 단어 검색으로 답합니다."
        } else {
            Write-Host ("벡터 채우기 끝: {0:N1}초" -f ((Get-Date) - $started).TotalSeconds)
        }
    }
    if ($ReaderProvider -and -not $SkipMeasure -and $HasCatalog) {
        $measure = @('--db', $Catalog)
        if ($Events) { $measure += @('--events', $Events) }
        $measure += 'measure-pictures'
        Write-Host "그림 쪽 측정 채우기: $Catalog"
        $started = Get-Date
        Invoke-Product 'research_harness' $measure
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "그림 쪽 측정을 미리 채우지 못했습니다(위 오류 코드). 첫 질문 때 필요한 쪽만 측정합니다."
        } else {
            Write-Host ("그림 쪽 측정 끝: {0:N1}초" -f ((Get-Date) - $started).TotalSeconds)
        }
    }
    $serve = @('--db', $Catalog, '--principal', $Principal, '--collection', $Collection, '--port', "$Port")
    if ($Approved) { $serve += @('--approved', $Approved) }
    if ($UploadDir) { $serve += @('--upload-dir', $UploadDir) }
    if ($Events) { $serve += @('--events', $Events) }
    if ($UiDir) { $serve += @('--ui-dir', $UiDir) }
    if ($Embeddings -eq 'Off') { $serve += '--no-embeddings' }
    elseif ($Off) { $serve += '--no-dense' }
    if ($Embeddings -in 'Ask','On') { $serve += @('--embedding-choice', $Embeddings.ToLowerInvariant()) }
    if ($Model) { $serve += @('--dense-model', $Model) }
    if ($Cache) { $serve += @('--dense-cache', $Cache) }
    if ($Device) { $serve += @('--dense-device', $Device) }
    if ($ReaderProvider) { $serve += @('--reader-provider', $ReaderProvider) }
    if ($ReaderModelId) { $serve += @('--reader-model-id', $ReaderModelId) }
    if ($ReaderEffort) { $serve += @('--reader-effort', $ReaderEffort) }
    if ($ReaderRequestTokens -gt 0) { $serve += @('--reader-request-tokens', "$ReaderRequestTokens") }
    if ($ReaderTotalTokens -gt 0) { $serve += @('--reader-total-tokens', "$ReaderTotalTokens") }
    Invoke-Product 'research_harness.web' $serve
    exit $LASTEXITCODE
} finally {
    $env:RH_DENSE = $previousDense
    $env:RH_KURE_MODEL = $previousKure
    $env:RH_KURE_OPENVINO_MODEL = $previousGraph
    $env:RH_KURE_AUTOINDEX = $previousAutoindex
    $env:OPENVINO_TELEMETRY_DISABLED = $previousTelemetry
    $env:PYTHONPATH = $previousPythonPath
    Pop-Location
}
