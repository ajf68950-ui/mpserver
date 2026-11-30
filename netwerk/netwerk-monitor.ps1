# netwerk-monitor.ps1
# Controleert elke paar seconden of het netwerk en internet werken en schrijft
# op wanneer iets wegvalt en weer terugkomt. Zo zie je na een storing precies
# hoe laat het begon, hoe lang het duurde en WAAR het misging:
#
#   router    = de Asus (192.168.178.1)
#   provider  = de eerste stap bij de provider (gateway achter het modem, wordt zelf gezocht)
#   internet  = 8.8.8.8 en 1.1.1.1 (Google en Cloudflare)
#   dns       = namen opzoeken via de router (google.nl)
#
# Logbestanden (in de map 'logs' naast dit script):
#   netwerk-JJJJ-MM-DD.log  alle veranderingen, plus elk uur een "nog in orde"-regel
#   storingen.log           alleen begin, einde en duur van internetstoringen
#
# Stoppen: Ctrl+C (of de taak stoppen als hij via Installeer-netwerkbewaking draait).

param(
    [string]$Router    = '192.168.178.1',
    # Gateway van de provider. Leeg = zelf zoeken (eerste stap na de router richting internet).
    [string]$Provider  = '',
    [string[]]$Internet = @('8.8.8.8', '1.1.1.1'),
    [string]$DnsNaam   = 'google.nl',
    [int]$Interval     = 10,     # seconden tussen controles
    [int]$Timeout      = 1500,   # ms per ping
    [int]$BewaarDagen  = 60
)

$ErrorActionPreference = 'Continue'
$logDir = Join-Path $PSScriptRoot 'logs'
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$storingenLog = Join-Path $logDir 'storingen.log'

function Schrijf([string]$tekst) {
    $nu = Get-Date
    $regel = '{0}  {1}' -f $nu.ToString('yyyy-MM-dd HH:mm:ss'), $tekst
    $bestand = Join-Path $logDir ('netwerk-{0}.log' -f $nu.ToString('yyyy-MM-dd'))
    Add-Content -Path $bestand -Value $regel -Encoding UTF8
    Write-Host $regel
}

function Schrijf-Storing([string]$tekst) {
    $regel = '{0}  {1}' -f (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), $tekst
    Add-Content -Path $storingenLog -Value $regel -Encoding UTF8
}

$pinger = New-Object System.Net.NetworkInformation.Ping
if (-not $Provider) {
    $prive = '^(10\.|127\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)'
    $hops = & tracert.exe -d -h 4 -w 1000 $Internet[0] 2>$null |
        Select-String -Pattern '(\d{1,3}(\.\d{1,3}){3})\s*$' |
        ForEach-Object { $_.Matches[0].Groups[1].Value }
    $Provider = $hops | Where-Object { $_ -ne $Router -and $_ -notmatch $prive -and $_ -notin $Internet } | Select-Object -First 1
    if (-not $Provider) { $Provider = $Internet[0] }
}
function Test-Ping([string]$adres) {
    try {
        $r = $pinger.Send($adres, $Timeout)
        return ($r.Status -eq [System.Net.NetworkInformation.IPStatus]::Success)
    } catch {
        return $false
    }
}

function Test-Dns {
    try {
        $r = Resolve-DnsName -Name $DnsNaam -Server $Router -DnsOnly -QuickTimeout -ErrorAction Stop
        return [bool]($r | Where-Object { $_.Type -eq 'A' -or $_.Type -eq 'AAAA' })
    } catch {
        return $false
    }
}

function Doe-Controle {
    $internetOk = $false
    foreach ($ip in $Internet) {
        if (Test-Ping $ip) { $internetOk = $true; break }
    }
    return [ordered]@{
        router   = (Test-Ping $Router)
        provider = (Test-Ping $Provider)
        internet = $internetOk
        dns      = (Test-Dns)
    }
}

function Oude-Logs-Opruimen {
    $grens = (Get-Date).AddDays(-$BewaarDagen)
    Get-ChildItem -Path $logDir -Filter 'netwerk-*.log' -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -lt $grens } |
        Remove-Item -Force -ErrorAction SilentlyContinue
    Get-ChildItem -Path $logDir -Filter 'router-*.log' -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -lt $grens } |
        Remove-Item -Force -ErrorAction SilentlyContinue
}

function Status-Tekst($s) {
    ($s.Keys | ForEach-Object { '{0} {1}' -f $_, $(if ($s[$_]) { 'OK' } else { 'WEG' }) }) -join ' | '
}

# Een onderdeel telt pas als WEG na 2 mislukte controles op rij (een enkel verloren
# pakketje is geen storing). Terug naar OK gaat meteen.
$namen   = @('router', 'provider', 'internet', 'dns')
$status  = [ordered]@{}
$misluk  = @{}
foreach ($n in $namen) { $status[$n] = $true; $misluk[$n] = 0 }

Schrijf ('Netwerkmonitor gestart op {0}. Router {1}, provider {2}, internet {3}, dns {4} via router. Elke {5} s.' -f `
    $env:COMPUTERNAME, $Router, $Provider, ($Internet -join '/'), $DnsNaam, $Interval)

$eerste = Doe-Controle
foreach ($n in $namen) { $status[$n] = $eerste[$n] }
Schrijf ('Begintoestand: ' + (Status-Tekst $status))
if (-not $eerste.provider -and $eerste.internet) {
    Schrijf ('Let op: provider-gateway {0} antwoordt niet op ping terwijl internet wel werkt. ' -f $Provider +
             'Die gateway blokkeert ping waarschijnlijk; kijk dan vooral naar router/internet/dns.')
}

$storingBegin = $null
if (-not $eerste.internet) {
    $storingBegin = Get-Date
    Schrijf-Storing ('STORING BEGONNEN (al bij start monitor). ' + (Status-Tekst $status))
}
$laatsteHartslag = Get-Date
$laatsteOpruim   = Get-Date
Oude-Logs-Opruimen

while ($true) {
    Start-Sleep -Seconds $Interval
    $nu = Doe-Controle
    $oud = Status-Tekst $status
    $nieuwStatus = [ordered]@{}
    foreach ($n in $namen) {
        if ($nu[$n]) {
            $misluk[$n] = 0
            $nieuwStatus[$n] = $true
        } else {
            $misluk[$n]++
            $nieuwStatus[$n] = if ($misluk[$n] -ge 2) { $false } else { $status[$n] }
        }
    }

    $veranderd = @($namen | Where-Object { $nieuwStatus[$_] -ne $status[$_] })
    if ($veranderd.Count -gt 0) {
        $wat = ($veranderd | ForEach-Object {
            '{0} {1}' -f $_, $(if ($nieuwStatus[$_]) { 'is TERUG' } else { 'is WEG' })
        }) -join ', '
        $status = $nieuwStatus
        Schrijf ('VERANDERING: {0}.  Nu: {1}' -f $wat, (Status-Tekst $status))

        if (-not $status.internet -and -not $storingBegin) {
            $storingBegin = (Get-Date).AddSeconds(-$Interval)   # tweede mislukte controle; begin ligt eerder
            Schrijf-Storing ('STORING BEGONNEN (ongeveer {0}). {1}' -f $storingBegin.ToString('HH:mm:ss'), (Status-Tekst $status))
        } elseif ($status.internet -and $storingBegin) {
            $duur = (Get-Date) - $storingBegin
            Schrijf-Storing ('STORING VOORBIJ na {0:N0} min ({1}). Begonnen {2}.' -f `
                $duur.TotalMinutes, $duur.ToString('hh\:mm\:ss'), $storingBegin.ToString('yyyy-MM-dd HH:mm:ss'))
            $storingBegin = $null
        } elseif (-not $status.internet -and $storingBegin) {
            Schrijf-Storing ('  tijdens storing: ' + (Status-Tekst $status))
        }
    }

    if (((Get-Date) - $laatsteHartslag).TotalMinutes -ge 60) {
        Schrijf ('Nog actief. ' + (Status-Tekst $status))
        $laatsteHartslag = Get-Date
    }
    if (((Get-Date) - $laatsteOpruim).TotalHours -ge 24) {
        Oude-Logs-Opruimen
        $laatsteOpruim = Get-Date
    }
}
