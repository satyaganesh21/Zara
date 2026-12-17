$ErrorActionPreference = 'Stop'

$manifestPath = Join-Path $PSScriptRoot '..\src-tauri\gen\android\app\src\main\AndroidManifest.xml'
if (-not (Test-Path $manifestPath)) {
    throw 'Android project not found. Run npm run android:init first.'
}

[xml]$manifest = Get-Content -Path $manifestPath -Raw
$androidNamespace = 'http://schemas.android.com/apk/res/android'
$requiredPermissions = @(
    'android.permission.INTERNET',
    'android.permission.RECORD_AUDIO'
)

foreach ($permission in $requiredPermissions) {
    $exists = $false
    foreach ($node in $manifest.DocumentElement.SelectNodes('uses-permission')) {
        if ($node.GetAttribute('name', $androidNamespace) -eq $permission) {
            $exists = $true
            break
        }
    }

    if (-not $exists) {
        $permissionNode = $manifest.CreateElement('uses-permission')
        $permissionNode.SetAttribute('name', $androidNamespace, $permission)
        $manifest.DocumentElement.AppendChild($permissionNode) | Out-Null
    }
}

$manifest.Save($manifestPath)
Write-Output 'Android internet and microphone permissions are configured.'