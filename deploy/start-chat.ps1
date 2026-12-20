param(
    [ValidateSet('none','openai','anthropic','haiku','gemini','azure','ollama')][string]$Provider = 'none',
    [ValidateRange(1024,65535)][int]$Port = 19439,
    [string]$Python,
    [string]$DenseModel,
    [string]$ApiModel,
    [string]$KureModel,
    [string]$KurePackages,
    [string]$VisualLayoutConfig,
    [switch]$VisualRead,
    [switch]$EmptyWorkspace,
    [switch]$PrepareDemo,
    [switch]$CheckOnly,
    [ValidateSet('desktop','standard','expanded')][string]$GuestMode = $(if ($env:AKASHA_GUEST_MODE) { $env:AKASHA_GUEST_MODE } else { 'desktop' }),
    [ValidateSet('Auto','Ask','On','Off')][string]$Embeddings = 'Auto',
    [ValidateSet('Off','Shadow','Active')][string]$FeedbackRanking = 'Active',
    [switch]$AzureD8sV5
)
$ErrorActionPreference = 'Stop'
if ($PrepareDemo -and ($EmptyWorkspace -or $GuestMode -ne 'desktop' -or $Embeddings -in 'Off','Ask')) {
    throw 'PrepareDemo needs the desktop preset and automatic or enabled embeddings.'
}
if ($Embeddings -eq 'Off') {
    $DenseModel = $KureModel = $KurePackages = $null
}
if ($DenseModel -and $KureModel) { throw 'Choose one local search model.' }
if ($KurePackages -and !$KureModel) { throw 'Specify -KureModel with -KurePackages.' }
if ($KureModel) {
    $KureModel = (Resolve-Path -LiteralPath $KureModel).Path
    if (!(Test-Path -LiteralPath (Join-Path $KureModel 'model.safetensors') -PathType Leaf)) {
        throw 'Specify the verified local KURE-Sparse-nano directory.'
    }
    if ($KurePackages) { $KurePackages = (Resolve-Path -LiteralPath $KurePackages).Path }
}
if ($VisualLayoutConfig) {
    $VisualLayoutConfig = (Resolve-Path -LiteralPath $VisualLayoutConfig).Path
    if (!(Test-Path -LiteralPath $VisualLayoutConfig -PathType Leaf)) {
        throw 'Specify an existing host visual layout configuration JSON file.'
    }
    try {
        $layoutCfg = Get-Content -LiteralPath $VisualLayoutConfig -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {
        throw "Invalid visual layout configuration JSON: $VisualLayoutConfig"
    }
    foreach ($key in @('python','worker','small','heron')) {
        $val = $layoutCfg.$key
        if ([string]::IsNullOrWhiteSpace([string]$val) -or !(Test-Path -LiteralPath ([string]$val))) {
            throw "Visual layout config entry '$key' must point to an existing host path."
        }
    }
    if ($null -ne $layoutCfg.cpu_cores) {
        $cores = $layoutCfg.cpu_cores
        if ($cores -isnot [int] -and $cores -isnot [long] -or $cores -lt 1 -or $cores -gt 2) {
            throw 'Visual layout cpu_cores must be 1 or 2.'
        }
    }
    if ($null -ne $layoutCfg.pythonpath) {
        foreach ($entry in @($layoutCfg.pythonpath)) {
            if ([string]::IsNullOrWhiteSpace([string]$entry) -or !(Test-Path -LiteralPath ([string]$entry) -PathType Container)) {
                throw "Visual layout pythonpath entry '$entry' must be an existing directory."
            }
        }
    }
}
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$localPython = Join-Path $repo '.venv\Scripts\python.exe'
$localModel = Join-Path $repo 'models\bge-m3'
$localKure = $null
if ($Embeddings -ne 'Off' -and !$DenseModel) {
    . (Join-Path $PSScriptRoot 'local-kure.ps1')
    $installedKure = Get-AkashaLocalKure -Root $repo
    if (!$KureModel -and $env:RH_KURE_MODEL) { $KureModel = $env:RH_KURE_MODEL }
    if ($installedKure -and (!$KureModel -or $KureModel -eq $installedKure.Model)) {
        $localKure = $installedKure
        $KureModel = $installedKure.Model
    }
}
if (!$Python) {
    if (Test-Path -LiteralPath $localPython) {
        $Python = $localPython
    } else {
        $Python = (Get-Command python -CommandType Application | Select-Object -First 1).Source
    }
}
if ($Embeddings -ne 'Off' -and !$DenseModel -and !$KureModel -and (Test-Path -LiteralPath $localModel)) {
    Write-Warning 'Local KURE + OpenVINO profile unavailable. Using the installed BGE-M3 model.'
    $DenseModel = $localModel
}
if ($PrepareDemo -and !$KureModel) { throw 'PrepareDemo requires a local KURE model.' }
$graph = $env:RH_KURE_OPENVINO_MODEL
if ($localKure -and !$graph) { $graph = $localKure.Graph }
if ($AzureD8sV5 -and $Embeddings -ne 'Off') {
    if (!$KureModel -or !$graph -or !(Test-Path -LiteralPath $graph -PathType Leaf)) {
        throw 'The D8s_v5 profile requires KURE and its local OpenVINO graph.'
    }
    Write-Output 'Azure D8s_v5: up to 4 inference threads, one document window per batch.'
}
if ($KureModel -and $graph) { Write-Output 'Embedding profile: KURE-Sparse-nano (OpenVINO CPU documents and queries)' }
elseif ($KureModel) { Write-Output 'Embedding profile: KURE-Sparse-nano (PyTorch CPU)' }
elseif ($DenseModel) { Write-Output 'Embedding profile: BGE-M3' }
elseif ($Embeddings -eq 'Off') { Write-Output 'Embedding profile: disabled' }
$Provider = $Provider.ToLowerInvariant()
# Keep image previews available when a reader is attached later in Settings.
$enableVisualRead = $VisualRead -or ($Provider -in @('none','azure') -and !$PSBoundParameters.ContainsKey('VisualRead'))
if ($Provider -eq 'haiku') { $Provider = 'anthropic' }
$keyName = @{openai='OPENAI_API_KEY'; anthropic='ANTHROPIC_API_KEY'; gemini='GEMINI_API_KEY'; azure='AZURE_OPENAI_API_KEY'}[$Provider]
if ($Provider -eq 'azure' -and (!$env:AZURE_OPENAI_ENDPOINT -or !($ApiModel -or $env:AZURE_OPENAI_DEPLOYMENT))) {
    throw 'Set AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_DEPLOYMENT before choosing Azure.'
}
if ($keyName -and [string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($keyName))) {
    throw "Set $keyName on the host before choosing $Provider."
}
if ($Provider -eq 'ollama') {
    if (!$ApiModel -or $ApiModel -notmatch '^[a-zA-Z0-9][a-zA-Z0-9_.:/-]*$') { throw 'Specify an installed Ollama model with -ApiModel.' }
} elseif ($ApiModel -and (!$keyName -or $ApiModel -notmatch '^[a-zA-Z0-9][a-zA-Z0-9_.:-]*$')) { throw 'Invalid API model.' }
if ($CheckOnly) {
    if ($Provider -eq 'none') {
        $checkArgs = @('-B','-c',"from research_harness import web; print('Select an AI connection in Settings after startup.')")
    } else {
        $checkArgs = @('-B','-m','research_harness.guest_chat',$Provider)
    }
    if ($ApiModel) { $checkArgs += @('--model',$ApiModel) }
    Push-Location -LiteralPath $repo
    try {
        & $Python @checkArgs
        if ($LASTEXITCODE -ne 0) { throw 'Chat configuration check failed.' }
        if ($enableVisualRead) {
            & $Python -B -c "from research_harness import visual_read; raise SystemExit(0 if visual_read.renderer_available() else 1)"
            if ($LASTEXITCODE -ne 0) {
                if ($VisualRead) { throw 'PDF renderer check failed for -VisualRead.' }
                Write-Warning 'Image preview unavailable. Install pypdfium2 and Pillow to use image summaries.'
            } else {
                Write-Output 'Image preview ready. Sending images requires per-request approval.'
            }
        }
        if ($VisualLayoutConfig) {
            Write-Output "Host visual layout config OK ($VisualLayoutConfig)."
        }
    } finally {
        Pop-Location
    }
    return
}
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) { throw 'Port already in use.' }
$env:HF_HUB_OFFLINE = '1'
$env:HF_HUB_DISABLE_TELEMETRY = '1'
$env:TRANSFORMERS_OFFLINE = '1'
$env:PYTHONUTF8 = '1'
$env:TOKENIZERS_PARALLELISM = 'false'
$dir = Join-Path ([System.IO.Path]::GetTempPath()) ('akasha-chat-' + [guid]::NewGuid().ToString('N'))
[void](New-Item -ItemType Directory -Path $dir)
$limits = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'guest-chat-limits.json') -Raw | ConvertFrom-Json
$arguments = @('-B','-m','research_harness.web','--bind-host','127.0.0.1','--port',$Port,
    '--ui-dir','ui','--guest-root',('"' + $dir + '"'),'--guest-chat-switch',
    '--feedback-ranking',$FeedbackRanking.ToLowerInvariant(),
    '--topic-recommendations','--topic-discovery','--reader-request-seconds',$limits.request_seconds)
if ($null -ne $limits.request_tokens) { $arguments += @('--reader-request-tokens',$limits.request_tokens) }
if ($null -ne $limits.total_tokens) { $arguments += @('--reader-total-tokens',$limits.total_tokens) }
if ($Provider -ne 'none') { $arguments += @('--guest-chat',$Provider) }
if ($VisualLayoutConfig) {
    # Bind the worker cache root inside this run's --guest-root so layout_worker's workspace containment check passes.
    $runtimeLayout = [ordered]@{}
    foreach ($prop in $layoutCfg.PSObject.Properties) { $runtimeLayout[$prop.Name] = $prop.Value }
    $runtimeLayout['cache'] = (Join-Path $dir 'layout')
    $runtimeLayoutPath = Join-Path $dir 'layout-config.json'
    [System.IO.File]::WriteAllText($runtimeLayoutPath, ($runtimeLayout | ConvertTo-Json -Depth 6), [System.Text.UTF8Encoding]::new($false))
    $arguments += @('--visual-layout-config',('"' + $runtimeLayoutPath + '"'))
}
if ($enableVisualRead) { $arguments += '--visual-read' }
if ($EmptyWorkspace) { $arguments += '--no-demo-documents' }
if ($PrepareDemo) { $arguments += '--prepare-demo' }
if ($Embeddings -eq 'Off') { $arguments += '--no-embeddings' }
elseif ($Embeddings -in 'Ask','On') { $arguments += @('--embedding-choice',$Embeddings.ToLowerInvariant()) }
if ($DenseModel) { $arguments += @('--dense-model',('"' + (Resolve-Path -LiteralPath $DenseModel).Path + '"')) }
if ($ApiModel) { $arguments += @('--reader-model-id',$ApiModel) }
$previousKure = $env:RH_KURE_MODEL
$previousGraph = $env:RH_KURE_OPENVINO_MODEL
$previousEmbeddingProfile = $env:AKASHA_EMBEDDING_PROFILE
$previousTelemetry = $env:OPENVINO_TELEMETRY_DISABLED
$previousDense = $env:RH_DENSE
$previousAutoindex = $env:RH_KURE_AUTOINDEX
$previousPythonPath = $env:PYTHONPATH
$previousCuda = $env:CUDA_VISIBLE_DEVICES
$previousGuestMode = $env:AKASHA_GUEST_MODE
$previousVerifier = $env:_AKASHA_LOCAL_VERIFIER
try {
    if (!$env:AKASHA_ENTRY_PASSWORD_FILE) {
        Push-Location -LiteralPath $repo
        try {
            $verifier = & $Python -B -m research_harness.local_entry
            if ($LASTEXITCODE -ne 0 -or $verifier -notmatch '^[0-9a-f]{96}$') { throw 'Set a valid entry password.' }
            $env:_AKASHA_LOCAL_VERIFIER = $verifier
        } finally {
            Pop-Location
        }
    } elseif (!(Test-Path -LiteralPath $env:AKASHA_ENTRY_PASSWORD_FILE -PathType Leaf)) {
        throw 'Set AKASHA_ENTRY_PASSWORD_FILE to an absolute secret file path.'
    }
    $env:AKASHA_GUEST_MODE = $GuestMode.ToLowerInvariant()
    $env:CUDA_VISIBLE_DEVICES = '-1'
    $packages = @()
    if ($Embeddings -eq 'On' -and !$KureModel) { $env:RH_DENSE = 'on' }
    if ($KureModel) {
        $arguments += '--no-dense'
        $env:RH_DENSE = 'off'
        $env:RH_KURE_MODEL = $KureModel
        $env:RH_KURE_AUTOINDEX = 'on'
        $env:RH_KURE_OPENVINO_MODEL = $graph
        if ($AzureD8sV5) { $env:AKASHA_EMBEDDING_PROFILE = 'azure-d8s-v5' }
        $env:OPENVINO_TELEMETRY_DISABLED = '1'
        if ($localKure) { $packages = $localKure.Packages }
        if ($KurePackages) { $packages = @($KurePackages) + $packages }
    } elseif ($DenseModel -or $Embeddings -eq 'Off') {
        $env:RH_KURE_MODEL = $env:RH_KURE_AUTOINDEX = $env:RH_KURE_OPENVINO_MODEL = $null
    }
    $env:PYTHONPATH = (($packages + @($previousPythonPath)) | Where-Object { $_ } | Select-Object -Unique) -join [IO.Path]::PathSeparator
    $process = Start-Process -FilePath $Python -WorkingDirectory $repo -ArgumentList $arguments -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $dir 'server.log') -RedirectStandardError (Join-Path $dir 'errors.log')
} finally {
    $env:RH_KURE_MODEL = $previousKure
    $env:RH_KURE_OPENVINO_MODEL = $previousGraph
    $env:AKASHA_EMBEDDING_PROFILE = $previousEmbeddingProfile
    $env:OPENVINO_TELEMETRY_DISABLED = $previousTelemetry
    $env:RH_DENSE = $previousDense
    $env:RH_KURE_AUTOINDEX = $previousAutoindex
    $env:PYTHONPATH = $previousPythonPath
    $env:CUDA_VISIBLE_DEVICES = $previousCuda
    $env:_AKASHA_LOCAL_VERIFIER = $previousVerifier
    $env:AKASHA_GUEST_MODE = $previousGuestMode
}
$url = "http://127.0.0.1:$Port"
$startupSeconds = if ($PrepareDemo) { 3600 } else { 90 }
for ($attempt=0; $attempt -lt $startupSeconds; $attempt++) {
    if ($process.HasExited) { throw "Startup failed. See $dir\errors.log" }
    if (Select-String -LiteralPath (Join-Path $dir 'server.log') -SimpleMatch "Akasha at $url/" -Quiet) {
        Write-Output "Akasha ($Provider) $url/index.html#ask"
        Write-Output "Process $($process.Id), temporary files $dir"
        return
    }
    Start-Sleep -Seconds 1
}
throw "Startup not confirmed. Check process $($process.Id) and $dir\errors.log."
