# Netwerkbewaking

> Heb je een NAS met ZimaOS? Gebruik dan liever de container in [`zimaos`](zimaos/LEESMIJ.md):
> die draait altijd en heeft een webpagina met tijdlijn, storingen en het routerlogboek.

Hiermee zie je na een internetstoring precies **wanneer** het begon, **hoe lang** het duurde
en **waar** het misging (router, modem/hollandsnieuwe of verder op internet). Het logboek van
de router blijft bewaard, ook als je de stekker eruit trekt.

| Bestand | Wat het doet |
|---|---|
| `netwerk-monitor.ps1` | Test elke 10 s: router `192.168.178.1`, gateway van de provider (wordt zelf gezocht), internet (`8.8.8.8` en `1.1.1.1`) en DNS via de router. Schrijft alleen veranderingen op, plus elk uur "nog actief". |
| `syslog-ontvanger.ps1` | Ontvangt het systeemlogboek van de Asus (UDP 514) en slaat het per dag op. |
| `Installeer-netwerkbewaking.ps1` | Eenmalig, als administrator: firewallregel en twee taken die bij het opstarten van Windows starten. |
| `Start-netwerkbewaking.bat` | Beide scripts handmatig starten, om het te proberen. |

Alles komt in de map `logs` naast de scripts:

- `storingen.log`: alleen de storingen, met begin, einde en duur. **Dit bestand kijk je als eerste na.**
- `netwerk-JJJJ-MM-DD.log`: elke verandering, bijvoorbeeld `provider is WEG`.
- `router-JJJJ-MM-DD.log`: het routerlogboek, met de tijd van de pc ervoor.

## Instellen

1. Zet de map `netwerk` op de server-pc. Die pc moet altijd aan staan en met een **kabel** aan de router zitten.
2. Rechtsklik op **Windows PowerShell** > **Als administrator uitvoeren** en typ:
   ```
   cd "<pad naar de map netwerk>"
   powershell -ExecutionPolicy Bypass -File .\Installeer-netwerkbewaking.ps1
   ```
   Aan het eind staat welk IP-adres je in de router moet invullen.
3. Ga in de router (`https://192.168.178.1:8443` of `http://192.168.178.1`) naar
   **Systeemlogboek > Algemeen logboek** (of **Beheer > Systeem**, afhankelijk van de firmware):
   - **Externe logserver**: het IP-adres van de server-pc
   - **Poort**: `514`
   - Toepassen
4. Ga in de router naar **WAN > Internetverbinding > Netwerkbewaking** en vink **DNS-query** en **Ping** aan
   (ping-doel bijvoorbeeld `8.8.8.8`). Dan ziet de router het zelf als het internet wegvalt.
5. Controleer na een minuut of er in `logs` een `netwerk-...log` en een `router-...log` staan.

Weghalen: `powershell -ExecutionPolicy Bypass -File .\Installeer-netwerkbewaking.ps1 -Verwijder`

## Na een storing lezen

Laat de router eerst even aan staan (de monitor ziet het dan) en kijk in `storingen.log` en `netwerk-...log`:

| Wat er staat | Betekenis |
|---|---|
| `router WEG` | De pc kan de router niet bereiken: kabel, switch of de router zelf. |
| `router OK`, `provider WEG`, `internet WEG` | Er komt niets meer door de router en het modem. Hielp alleen een herstart van de router? Dan ligt het aan de router. Hielp alleen een herstart van het modem? Dan ligt het aan het modem. |
| `provider OK`, `internet WEG` | De verbinding met hollandsnieuwe staat, maar verder komt niets door. Dat ligt bij hollandsnieuwe. Bel ze met de tijden uit `storingen.log`. |
| `internet OK`, `dns WEG` | Alleen het opzoeken van namen werkt niet. Stel als DNS `1.1.1.1` en `8.8.8.8` in. |

Kijk in `router-...log` rond hetzelfde tijdstip of de router iets meldde, bijvoorbeeld `WAN`, `dhcp` of `link down`.

Opmerking: sommige providers laten hun gateway niet pingen. Staat bij de start al
`provider WEG` terwijl `internet OK` is, negeer `provider` dan. Na een nieuw WAN-adres van
hollandsnieuwe (in het routerlogboek: `dhcp client: bound ... via <gateway>`) start je de monitor
met `-Provider <nieuwe gateway>`.
