# Netwerkbewaking op ZimaOS

Eén container die:

- elke 10 seconden de **router**, de **gateway van hollandsnieuwe**, het **internet** (8.8.8.8 en 1.1.1.1)
  en **DNS** (namen opzoeken via de router) test;
- **storingen** vastlegt met begin, einde, duur en verloop;
- je **internetadres** (WAN-IP) bijhoudt en opschrijft wanneer het verandert (via het routerlogboek en elke 10 minuten via Cloudflare `1.1.1.1/cdn-cgi/trace`);
- het **logboek van de Asus-router** ontvangt (syslog, UDP 514) en per dag bewaart;
- alles laat zien op een webpagina: `http://<ip-van-de-NAS>:8095`.

Er is niets te bouwen: de container gebruikt het standaard image `python:3.12-alpine` en start
`netwerkbewaking.py` uit de map op de NAS.

## Installeren

1. **Script op de NAS zetten.** Open ZimaOS in Chrome, ga naar **Files**, open `AppData`, maak de map
   `netwerkbewaking` aan en upload daarin `netwerkbewaking.py`.
   Het pad moet `/DATA/AppData/netwerkbewaking/netwerkbewaking.py` zijn.
2. **App toevoegen.** In ZimaOS: **App Store** > rechtsboven **+** of **Custom Install** > **Import**.
   Plak de inhoud van `docker-compose.yml` en klik op **Submit** en daarna **Install**.
3. **Openen.** Klik op de app **Netwerkbewaking** of ga naar `http://<ip-van-de-NAS>:8095`.
4. **Router instellen** (`http://192.168.178.1`):
   - **Systeemlogboek > Algemeen logboek > Externe logserver**: IP-adres van de NAS, poort `514`. Toepassen.
   - **WAN > Internetverbinding > Netwerkbewaking**: **DNS-query** en **Ping** aanvinken (doel `8.8.8.8`).
5. Op de webpagina moet de tegel **Routerlogboek** na een minuut op **Ontvangt** staan.

De NAS moet met een **kabel** aan de router zitten en altijd aan staan.

## Waar staat wat

In `/DATA/AppData/netwerkbewaking/logs` (ook te downloaden via de webpagina):

| Bestand | Inhoud |
|---|---|
| `storingen.json` | Alle storingen met begin, einde, duur en verloop |
| `wan.json` | Huidig en vorig internetadres |
| `netwerk-JJJJ-MM-DD.log` | Elke verandering ("provider is WEG"), plus elk uur "nog actief" |
| `router-JJJJ-MM-DD.log` | Het routerlogboek, met de tijd van de NAS ervoor |
| `historie-JJJJ-MM-DD.jsonl` | Per minuut hoeveel tests gelukt zijn (voor de tijdlijn) |

Na 60 dagen worden oude dagbestanden opgeruimd (`BEWAAR_DAGEN`).

## Na een storing lezen

| Wat je ziet | Betekenis |
|---|---|
| Router **Weg** | De NAS kan de router niet bereiken: kabel, switch of de router zelf. |
| Router werkt, provider en internet **Weg** | Er komt niets meer door de router of het modem. Hielp alleen een herstart van de router? Dan ligt het aan de router. |
| Provider werkt, internet **Weg** | De verbinding met hollandsnieuwe staat, maar verder komt niets door. Dat ligt bij hollandsnieuwe. |
| Internet werkt, DNS **Weg** | Alleen het opzoeken van namen werkt niet. |

Laat de router bij een storing eerst een minuut aan staan, zodat de monitor kan vastleggen wat er weg is.

Antwoordt de gateway van de provider niet op ping (de pagina meldt dat), negeer dan "provider".
De gateway wordt zelf gezocht; krijgt de router een ander WAN-adres, dan vindt de monitor de nieuwe vanzelf.

## Instellingen

Aan te passen in ZimaOS bij de app > **Settings** (omgevingsvariabelen):

| Variabele | Standaard | |
|---|---|---|
| `ROUTER` | `192.168.178.1` | IP van de Asus |
| `PROVIDER` | `auto` | Gateway van de provider; `auto` zoekt hem zelf (en elke 6 uur opnieuw) |
| `INTERNET` | `8.8.8.8,1.1.1.1` | Internetadressen om te pingen |
| `DNS_NAAM` | `google.nl` | Domein voor de DNS-test |
| `INTERVAL` | `10` | Seconden tussen tests |
| `WEB_POORT` | `8095` | Poort van de webpagina |
| `SYSLOG_POORT` | `514` | Poort voor het routerlogboek |
| `BEWAAR_DAGEN` | `60` | Hoe lang logbestanden blijven staan |
