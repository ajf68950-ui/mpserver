# syslog-ontvanger.ps1
# Ontvangt het systeemlogboek van de Asus-router (syslog via UDP) en slaat het op
# in de map 'logs' naast dit script: router-JJJJ-MM-DD.log.
# Zo blijft het routerlogboek bewaard, ook als je de router herstart of de stekker
# eruit trekt (het logboek in de router zelf is dan weg).
#
# In de router: Systeemlogboek > Algemeen logboek > Externe logserver = IP van deze pc,
# poort 514. De Windows-firewall moet UDP 514 doorlaten (Installeer-netwerkbewaking.ps1
# regelt dat).
#
# Stoppen: Ctrl+C (of de taak stoppen als hij via Installeer-netwerkbewaking draait).

param(
    [int]$Poort = 514
)

$logDir = Join-Path $PSScriptRoot 'logs'
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }

function Schrijf([string]$regel) {
    $bestand = Join-Path $logDir ('router-{0}.log' -f (Get-Date).ToString('yyyy-MM-dd'))
    Add-Content -Path $bestand -Value $regel -Encoding UTF8
}

try {
    $udp = New-Object System.Net.Sockets.UdpClient($Poort)
} catch {
    $fout = 'Kan UDP-poort {0} niet openen: {1}' -f $Poort, $_.Exception.Message
    Write-Host $fout
    Schrijf ('{0}  [ontvanger] {1}' -f (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), $fout)
    exit 1
}

$start = '{0}  [ontvanger] Gestart op {1}, luistert op UDP {2}.' -f (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), $env:COMPUTERNAME, $Poort
Write-Host $start
Schrijf $start

$afzender = New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Any, 0)
try {
    while ($true) {
        try {
            $bytes = $udp.Receive([ref]$afzender)
        } catch {
            Start-Sleep -Seconds 1
            continue
        }
        $tekst = [System.Text.Encoding]::UTF8.GetString($bytes).TrimEnd("`r", "`n", [char]0)
        # Syslog-prioriteit aan het begin (bijv. "<30>") weghalen
        $tekst = $tekst -replace '^<\d{1,3}>', ''
        # Eigen tijd van deze pc ervoor: de routerklok staat na een herstart even op 1 januari
        $regel = '{0}  {1}  {2}' -f (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), $afzender.Address, $tekst
        Schrijf $regel
    }
} finally {
    $udp.Close()
}
