param([Parameter(Mandatory=$true)][string]$Root)
$ErrorActionPreference = 'Stop'
$Root = [IO.Path]::GetFullPath($Root)
$statusPath = Join-Path $Root '.server-control\status.json'
$stopPath = Join-Path $Root '.server-control\notify-stop'
$seen = ''
$previousStatus = ''
$lastError = ''
function WriteNotificationError([string]$Message) {
    try {
        $folder = Join-Path $env:LOCALAPPDATA 'ClassroomControl\Logs'
        [IO.Directory]::CreateDirectory($folder) | Out-Null
        $path = Join-Path $folder 'notifications.log'
        if ((Test-Path -LiteralPath $path) -and (Get-Item -LiteralPath $path).Length -gt 1MB) {
            Move-Item -LiteralPath $path -Destination (Join-Path $folder 'notifications.previous.log') -Force
        }
        Add-Content -LiteralPath $path -Encoding UTF8 -Value ((Get-Date -Format o) + ' ' + $Message)
    } catch { }
}
function Test-StateFresh([pscustomobject]$State) {
    if ($State.status -eq 'ready') {
        if (-not $State.pid -or -not $State.created) { return $false }
        try {
            $proc = Get-Process -Id ([int]$State.pid) -ErrorAction Stop
            $created = ([DateTimeOffset]$proc.StartTime.ToUniversalTime()).ToUnixTimeMilliseconds() / 1000.0
            return ([Math]::Abs($created - [double]$State.created) -lt 2.0)
        } catch {
            return $false
        }
    }
    if ($State.status -eq 'failed') {
        if (-not $State.updated_at) { return $false }
        $bootEpoch = ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() - [Environment]::TickCount64) / 1000.0
        return ([double]$State.updated_at -ge ($bootEpoch - 5.0))
    }
    return $false
}
$mutex = New-Object Threading.Mutex($false, 'Local\ClassroomControlServerNotifications')
if (-not $mutex.WaitOne(0)) { exit 0 }
try {
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] | Out-Null
    while (-not (Test-Path -LiteralPath $stopPath)) {
        try {
            if (Test-Path -LiteralPath $statusPath) {
                $state = Get-Content -LiteralPath $statusPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $key = "$($state.instance)/$($state.status)"
                if (($state.status -in @('ready','failed')) -and $key -ne $seen) {
                    if (-not (Test-StateFresh $state)) {
                        # Ignore stale status.json left behind before reboot or abrupt shutdown.
                        $seen = $key
                    } else {
                        if (-not ($state.status -eq 'failed' -and $previousStatus -eq 'failed')) {
                            $isReady = $state.status -eq 'ready'
                            # Unicode via JSON file avoids Windows PowerShell's ANSI script decoding.
                            $messages = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'notification-text.json') -Raw -Encoding UTF8 | ConvertFrom-Json
                            $body = if ($isReady) { $messages.ready } else { $messages.failed }
                            $route = if ($isReady) { 'open' } else { 'logs' }
                            $title = [Security.SecurityElement]::Escape($messages.title)
                            $body = [Security.SecurityElement]::Escape($body)
                            $icon = [Security.SecurityElement]::Escape((New-Object Uri((Join-Path $PSScriptRoot 'assets\server.png'))).AbsoluteUri)
                            $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
                            $xml.LoadXml("<toast activationType='protocol' launch='classroomserver:$route'><visual><binding template='ToastGeneric'><image placement='appLogoOverride' src='$icon'/><text>$title</text><text>$body</text></binding></visual></toast>")
                            $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
                            $toast.Tag = 'server-status'
                            $toast.Group = 'startup'
                            [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('ClassroomControl.Server').Show($toast)
                        }
                        $seen = $key
                        $previousStatus = $state.status
                    }
                }
            }
        } catch {
            # Notification availability must never affect the SYSTEM server.
            # Retry only when the next state is observed; avoid notification storms.
            $seen = $key
            if ($_.Exception.Message -ne $lastError) {
                $lastError = $_.Exception.Message
                WriteNotificationError $lastError
            }
        }
        Start-Sleep -Seconds 2
    }
} catch {
    WriteNotificationError $_.Exception.Message
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
