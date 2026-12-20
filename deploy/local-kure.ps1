# Optional runtime files are provisioned independently of the repository.
function Get-AkashaLocalKure {
    param([string]$Root)
    $model = Join-Path $Root 'models\kure-sparse-nano'
    $graph = Join-Path $Root 'models\kure-pooled.onnx'
    foreach ($file in @((Join-Path $model 'model.safetensors'), (Join-Path $model 'pooling.py'), $graph)) {
        if (!(Test-Path -LiteralPath $file -PathType Leaf)) { return $null }
    }
    return [pscustomobject]@{ Model=$model; Graph=$graph; Packages=@() }
}
