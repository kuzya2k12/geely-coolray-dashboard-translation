param([string]$QtEnv = "$PSScriptRoot\..\..\..\.ipk-qt")
$ErrorActionPreference = 'Stop'
$QtEnv = (Resolve-Path $QtEnv).Path
$bin = "$QtEnv\Lib\site-packages\PySide6"
function Invoke-QtToolChecked($program, [string[]]$arguments) {
    & $program @arguments
    if ($LASTEXITCODE -ne 0) { throw "$program exited with $LASTEXITCODE" }
}
$previous = $env:QT_FORCE_STDERR_LOGGING
Push-Location $PSScriptRoot
try {
    $env:QT_FORCE_STDERR_LOGGING = '1'
    New-Item -ItemType Directory -Force -Path assets,output | Out-Null
    $images = @{Day='0451'; Roadworks='1201'}
    foreach ($key in $images.Keys) {
        if (!(Test-Path "assets/$key.png")) {
            Copy-Item "../../FLASH/graphics/output/internal/$($images[$key]).png" "assets/$key.png"
        }
    }
    Invoke-QtToolChecked "$bin\qmllint.exe" @('-I', "$bin\qml", 'Cluster.qml', 'ClusterForm.ui.qml')
    foreach ($file in 'Cluster.qml','ClusterForm.ui.qml') {
        Invoke-QtToolChecked "$bin\qmlcachegen.exe" @('--only-bytecode','-o',"output/${file}c",$file)
    }
    Invoke-QtToolChecked "$bin\rcc.exe" @('--binary','cluster.qrc','-o','output/cluster.rcc')
    Invoke-QtToolChecked "$QtEnv\Scripts\python.exe" @('tests/preview_test.py')
} finally {
    $env:QT_FORCE_STDERR_LOGGING = $previous
    Pop-Location
}
