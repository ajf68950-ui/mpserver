# Installeer-netwerkbewaking.ps1
# Eenmalig uitvoeren als administrator. Doet het volgende:
#   1. Windows-firewall: UDP 514 binnen toestaan, alleen vanaf de router.
#   2. Twee geplande taken die bij het opstarten van Windows starten (ook zonder
#      dat iemand inlogt) en vanzelf herstarten als ze stoppen:
#        - Netwerkbewaking - monitor        (netwerk-monitor.ps1)
#        - Netwerkbewaking - routerlogboek  (syslog-ontvanger.ps1)
#   3. Start beide taken meteen.
#
# Ongedaan maken:  .\Installeer-netwerkbewaking.ps1 -Verwijder

param(
    [string]$Router = '192.168.178.1',
    [switch]$Verwijder
)

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host 'Start dit script als administrator (rechtsklik > Als administrator uitvoeren).' -ForegroundColor Red
    exit 1
}

$taken = @(
    @{ Naam = 'Netwerkbewaking - monitor';       Script = 'netwerk-monitor.ps1' },
    @{ Naam = 'Netwerkbewaking - routerlogboek'; Script = 'syslog-ontvanger.ps1' }
)
$firewallNaam = 'Netwerkbewaking routerlogboek (UDP 514)'

if ($Verwijder) {
    foreach ($t in $taken) {
        Stop-ScheduledTask -TaskName $t.Naam -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $t.Naam -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host ('Taak verwijderd: {0}' -f $t.Naam)
    }
    Remove-NetFirewallRule -DisplayName $firewallNaam -ErrorAction SilentlyContinue
    Write-Host 'Firewallregel verwijderd. De map logs is blijven staan.'
    exit 0
}

# 1. Firewall
Remove-NetFirewallRule -DisplayName $firewallNaam -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName $firewallNaam -Direction Inbound -Protocol UDP -LocalPort 514 `
    -RemoteAddress $Router -Action Allow -Profile Any | Out-Null
Write-Host ('Firewall: UDP 514 vanaf {0} toegestaan.' -f $Router)

# 2. Geplande taken
foreach ($t in $taken) {
    $pad = Join-Path $PSScriptRoot $t.Script
    if (-not (Test-Path $pad)) {
        Write-Host ('Niet gevonden: {0}' -f $pad) -ForegroundColor Red
        exit 1
    }
    $actie = New-ScheduledTaskAction -Execute 'powershell.exe' `
        -Argument ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $pad) `
        -WorkingDirectory $PSScriptRoot
    $trigger   = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $settings  = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew

    Unregister-ScheduledTask -TaskName $t.Naam -Confirm:$false -ErrorAction SilentlyContinue
    Register-ScheduledTask -TaskName $t.Naam -Action $actie -Trigger $trigger -Principal $principal `
        -Settings $settings -Description 'Zie netwerk\LEESMIJ.md' | Out-Null
    Start-ScheduledTask -TaskName $t.Naam
    Write-Host ('Taak aangemaakt en gestart: {0}' -f $t.Naam)
}

Write-Host ''
Write-Host ('Logbestanden komen in: {0}' -f (Join-Path $PSScriptRoot 'logs'))
$ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -like '192.168.178.*' } | Select-Object -ExpandProperty IPAddress
if ($ips) {
    Write-Host ('Vul in de router bij Externe logserver dit adres in: {0}' -f ($ips -join ' of '))
} else {
    Write-Host 'Zoek met ipconfig het 192.168.178.x-adres van deze pc en vul dat in de router in bij Externe logserver.'
}
