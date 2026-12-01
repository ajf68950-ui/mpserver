#!/usr/bin/env python3
"""Netwerkbewaking voor ZimaOS (Docker).

Doet drie dingen tegelijk:
  1. Test elke paar seconden de router, de gateway van de provider, internet en DNS
     en schrijft op wanneer iets wegvalt en terugkomt (met begin, einde en duur).
  2. Ontvangt het systeemlogboek van de Asus-router (syslog, UDP 514) en bewaart het
     per dag, zodat het niet verdwijnt als de router herstart.
  3. Laat alles zien op een webpagina (standaard poort 8095).

Alleen de standaardbibliotheek van Python; geen extra pakketten nodig.
Instellingen via omgevingsvariabelen (zie docker-compose.yml).
"""

import ipaddress
import json
import os
import random
import re
import socket
import struct
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import urlopen

# ---------------------------------------------------------------- instellingen

ROUTER = os.environ.get("ROUTER", "192.168.178.1")
# "auto": de eerste stap na de router wordt zelf gezocht (en elke 6 uur opnieuw).
PROVIDER_INSTELLING = os.environ.get("PROVIDER", "auto").strip() or "auto"
PROVIDER = None if PROVIDER_INSTELLING.lower() == "auto" else PROVIDER_INSTELLING
INTERNET = [x.strip() for x in os.environ.get("INTERNET", "8.8.8.8,1.1.1.1").split(",") if x.strip()]
DNS_SERVER = os.environ.get("DNS_SERVER", ROUTER)
DNS_NAAM = os.environ.get("DNS_NAAM", "google.nl")
INTERVAL = float(os.environ.get("INTERVAL", "10"))
TIMEOUT = float(os.environ.get("TIMEOUT", "1.5"))
WEB_POORT = int(os.environ.get("WEB_POORT", "8095"))
SYSLOG_POORT = int(os.environ.get("SYSLOG_POORT", "514"))
BEWAAR_DAGEN = int(os.environ.get("BEWAAR_DAGEN", "60"))
DATA = os.environ.get("DATA", "/data")
LOGS = os.path.join(DATA, "logs")

ONDERDELEN = ["router", "provider", "internet", "dns"]


def uitleg():
    return {
        "router": f"router ({ROUTER})",
        "provider": f"gateway provider ({PROVIDER})" if PROVIDER else "gateway provider (nog niet gevonden)",
        "internet": "internet (" + " / ".join(INTERNET) + ")",
        "dns": f"namen opzoeken via {DNS_SERVER}",
    }

os.makedirs(LOGS, exist_ok=True)


# ---------------------------------------------------------------- tijd (Nederland)
# Eigen berekening van zomer- en wintertijd, zodat het image geen tzdata nodig heeft.

def _laatste_zondag(jaar, maand):
    d = datetime(jaar + (maand == 12), maand % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def nu():
    utc = datetime.now(timezone.utc).replace(tzinfo=None)
    begin = _laatste_zondag(utc.year, 3).replace(hour=1)
    eind = _laatste_zondag(utc.year, 10).replace(hour=1)
    return utc + timedelta(hours=2 if begin <= utc < eind else 1)


def tijd(d=None):
    return (d or nu()).strftime("%Y-%m-%d %H:%M:%S")


def duur_tekst(sec):
    sec = int(max(0, sec))
    u, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if u:
        return f"{u} u {m} min"
    if m:
        return f"{m} min {s} s"
    return f"{s} s"


# ---------------------------------------------------------------- bestanden

_schrijf_lock = threading.Lock()


def schrijf_regel(bestandsnaam, regel):
    with _schrijf_lock:
        with open(os.path.join(LOGS, bestandsnaam), "a", encoding="utf-8") as f:
            f.write(regel + "\n")


def gebeurtenis(tekst):
    regel = f"{tijd()}  {tekst}"
    print(regel, flush=True)
    schrijf_regel(f"netwerk-{nu():%Y-%m-%d}.log", regel)


def oude_logs_opruimen():
    grens = time.time() - BEWAAR_DAGEN * 86400
    for naam in os.listdir(LOGS):
        pad = os.path.join(LOGS, naam)
        if re.match(r"^(netwerk|router|historie)-\d{4}-\d{2}-\d{2}\.(log|jsonl)$", naam):
            try:
                if os.path.getmtime(pad) < grens:
                    os.remove(pad)
            except OSError:
                pass


# ---------------------------------------------------------------- tests

def _checksum(b):
    if len(b) % 2:
        b += b"\0"
    s = sum(struct.unpack(f"!{len(b) // 2}H", b))
    s = (s >> 16) + (s & 0xFFFF)
    s += s >> 16
    return ~s & 0xFFFF


_ping_fout_gemeld = False


def ping(adres, timeout=TIMEOUT):
    """ICMP echo via een raw socket (container heeft NET_RAW nodig)."""
    global _ping_fout_gemeld
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
    except PermissionError:
        if not _ping_fout_gemeld:
            gebeurtenis("FOUT: geen rechten om te pingen. Geef de container cap_add: NET_RAW.")
            _ping_fout_gemeld = True
        return False
    try:
        ident, volgnr = random.randint(0, 0xFFFF), random.randint(0, 0xFFFF)
        inhoud = b"netwerkbewaking"
        kop = struct.pack("!BBHHH", 8, 0, 0, ident, volgnr)
        pakket = struct.pack("!BBHHH", 8, 0, _checksum(kop + inhoud), ident, volgnr) + inhoud
        doel = socket.gethostbyname(adres)
        s.sendto(pakket, (doel, 0))
        eind = time.monotonic() + timeout
        while True:
            rest = eind - time.monotonic()
            if rest <= 0:
                return False
            s.settimeout(rest)
            data, van = s.recvfrom(2048)
            ihl = (data[0] & 0x0F) * 4
            if len(data) < ihl + 8:
                continue
            typ, _, _, rid, rvolg = struct.unpack("!BBHHH", data[ihl:ihl + 8])
            if typ == 0 and rid == ident and rvolg == volgnr and van[0] == doel:
                return True
    except (socket.timeout, OSError):
        return False
    finally:
        s.close()


def dns_test(server=DNS_SERVER, naam=DNS_NAAM):
    """Vraagt een willekeurige subnaam op (zodat de cache van de router niet helpt).
    'Bestaat niet' (NXDOMAIN) telt ook als werkend: dan kwam er antwoord van buiten."""
    tid = random.randint(0, 0xFFFF)
    vraagnaam = f"nb{random.randint(0, 10**9)}.{naam}"
    q = struct.pack("!HHHHHH", tid, 0x0100, 1, 0, 0, 0)
    for deel in vraagnaam.split("."):
        q += bytes([len(deel)]) + deel.encode()
    q += b"\0" + struct.pack("!HH", 1, 1)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(TIMEOUT * 2)
        s.sendto(q, (server, 53))
        while True:
            data, _ = s.recvfrom(4096)
            if len(data) < 12:
                continue
            rid, vlaggen = struct.unpack("!HH", data[:4])
            if rid != tid:
                continue
            return (vlaggen & 0x000F) in (0, 3)
    except (socket.timeout, OSError):
        return False
    finally:
        s.close()


def _ttl_ping(doel, ttl, timeout=TIMEOUT):
    """Stuurt een ping met een korte TTL en geeft het adres terug dat 'time exceeded' meldt."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
    except PermissionError:
        return None
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, ttl)
        ident, volgnr = random.randint(0, 0xFFFF), random.randint(0, 0xFFFF)
        kop = struct.pack("!BBHHH", 8, 0, 0, ident, volgnr)
        pakket = struct.pack("!BBHHH", 8, 0, _checksum(kop + b"nb"), ident, volgnr) + b"nb"
        s.sendto(pakket, (doel, 0))
        eind = time.monotonic() + timeout
        while True:
            rest = eind - time.monotonic()
            if rest <= 0:
                return None
            s.settimeout(rest)
            data, van = s.recvfrom(2048)
            ihl = (data[0] & 0x0F) * 4
            if len(data) < ihl + 8 or data[ihl] != 11:
                continue
            binnen = data[ihl + 8:]                      # oorspronkelijke IP-kop + 8 bytes ICMP
            if len(binnen) < 28:
                continue
            ihl2 = (binnen[0] & 0x0F) * 4
            _, _, _, rid, rvolg = struct.unpack("!BBHHH", binnen[ihl2:ihl2 + 8])
            if rid == ident and rvolg == volgnr:
                return van[0]
    except (socket.timeout, OSError):
        return None
    finally:
        s.close()


def _is_thuisadres(adres):
    try:
        ip = ipaddress.ip_address(adres)
    except ValueError:
        return True
    return any(ip in ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8"))


def ontdek_provider():
    """Eerste stap na de router: het eerste adres buiten het thuisnetwerk op weg naar internet."""
    for doel in INTERNET:
        for ttl in (1, 2, 3, 4):
            adres = _ttl_ping(doel, ttl)
            if adres and adres != ROUTER and not _is_thuisadres(adres):
                return adres
    return None


def controle():
    resultaat = {}
    draden = []

    def doe(naam, functie):
        resultaat[naam] = functie()

    draden.append(threading.Thread(target=doe, args=("router", lambda: ping(ROUTER))))
    draden.append(threading.Thread(target=doe, args=("internet", lambda: any(ping(ip) for ip in INTERNET))))
    if PROVIDER:
        draden.append(threading.Thread(target=doe, args=("provider", lambda: ping(PROVIDER))))
    draden.append(threading.Thread(target=doe, args=("dns", dns_test)))
    for d in draden:
        d.start()
    for d in draden:
        d.join()
    if not PROVIDER:
        resultaat["provider"] = resultaat["internet"]   # nog niet gevonden: volgt internet
    return resultaat


def provider_bijwerken(melden=True):
    """Zoekt de gateway van de provider (alleen bij PROVIDER=auto) en meldt wijzigingen."""
    global PROVIDER
    if PROVIDER_INSTELLING.lower() != "auto":
        return
    gevonden = ontdek_provider()
    if gevonden and gevonden != PROVIDER:
        if melden:
            gebeurtenis(f"Gateway van de provider gevonden: {gevonden}" + (f" (was {PROVIDER})" if PROVIDER else ""))
        PROVIDER = gevonden


# ---------------------------------------------------------------- toestand

toestand_lock = threading.Lock()
toestand = {
    "gestart": tijd(),
    "laatste_controle": None,
    "status": {n: None for n in ONDERDELEN},      # True/False/None (nog onbekend)
    "sinds": {n: None for n in ONDERDELEN},
    "syslog": {"actief": False, "fout": None, "laatste": None, "aantal": 0},
    "provider_blokkeert_ping": False,
    "wan": {"ip": None, "sinds": None, "bron": None, "vorige": None, "laatste_check": None},
}

# ---------------------------------------------------------------- internetadres (WAN)

WAN_BESTAND = os.path.join(LOGS, "wan.json")
WAN_INTERVAL = int(os.environ.get("WAN_INTERVAL", "600"))   # seconden tussen controles


def _wan_laden():
    try:
        with open(WAN_BESTAND, encoding="utf-8") as f:
            d = json.load(f)
        toestand["wan"].update({k: d.get(k) for k in ("ip", "sinds", "bron", "vorige")})
    except (OSError, ValueError):
        pass


def _wan_opslaan():
    tmp = WAN_BESTAND + ".tmp"
    with _schrijf_lock:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({k: toestand["wan"][k] for k in ("ip", "sinds", "bron", "vorige")}, f)
        os.replace(tmp, WAN_BESTAND)


def wan_melden(ip, bron):
    """Nieuw waargenomen internetadres verwerken; schrijft een regel als het veranderd is."""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return
    with toestand_lock:
        w = toestand["wan"]
        w["laatste_check"] = tijd()
        oud = w["ip"]
        if ip == oud:
            return
        w["vorige"], w["ip"], w["sinds"], w["bron"] = oud, ip, tijd(), bron
    if oud:
        gebeurtenis(f"INTERNETADRES VERANDERD: {oud} -> {ip} (gezien via {bron}).")
    else:
        gebeurtenis(f"Internetadres: {ip} (gezien via {bron}).")
    _wan_opslaan()


def wan_ophalen():
    """Vraagt het eigen internetadres op bij Cloudflare (1.1.1.1/cdn-cgi/trace)."""
    for url in ("https://1.1.1.1/cdn-cgi/trace", "http://1.1.1.1/cdn-cgi/trace"):
        try:
            with urlopen(url, timeout=5) as r:
                tekst = r.read(4096).decode("utf-8", "replace")
            m = re.search(r"^ip=([0-9a-fA-F:.]+)$", tekst, re.M)
            if m:
                wan_melden(m.group(1), "Cloudflare")
                return
        except Exception:
            continue


_wan_laden()

STORINGEN_BESTAND = os.path.join(LOGS, "storingen.json")


def storingen_laden():
    try:
        with open(STORINGEN_BESTAND, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def storingen_opslaan(lijst):
    tmp = STORINGEN_BESTAND + ".tmp"
    with _schrijf_lock:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(lijst, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STORINGEN_BESTAND)


storingen = storingen_laden()


def status_tekst(s):
    return " | ".join(f"{n} {'OK' if s[n] else 'WEG'}" for n in ONDERDELEN)


class Historie:
    """Per minuut: hoeveel controles per onderdeel gelukt zijn."""

    def __init__(self):
        self.minuut = None
        self.ok = {n: 0 for n in ONDERDELEN}
        self.n = 0

    def voeg_toe(self, uitslag):
        m = nu().strftime("%Y-%m-%dT%H:%M")
        if self.minuut and m != self.minuut:
            self.wegschrijven()
        if self.minuut != m:
            self.minuut, self.ok, self.n = m, {x: 0 for x in ONDERDELEN}, 0
        self.n += 1
        for x in ONDERDELEN:
            self.ok[x] += 1 if uitslag[x] else 0

    def wegschrijven(self):
        if not self.minuut or not self.n:
            return
        regel = json.dumps({"m": self.minuut, "n": self.n, **{x[0]: self.ok[x] for x in ONDERDELEN}})
        schrijf_regel(f"historie-{self.minuut[:10]}.jsonl", regel)

    def huidig(self):
        if not self.minuut or not self.n:
            return None
        return {"m": self.minuut, "n": self.n, **{x[0]: self.ok[x] for x in ONDERDELEN}}


HIST = Historie()


def monitor():
    global storingen
    provider_bijwerken()
    gebeurtenis(f"Monitor gestart. Router {ROUTER}, provider {PROVIDER or 'nog niet gevonden'}, internet {'/'.join(INTERNET)}, "
                f"dns {DNS_NAAM} via {DNS_SERVER}. Elke {INTERVAL:g} s.")
    historie = HIST
    misluk = {n: 0 for n in ONDERDELEN}

    eerste = controle()
    with toestand_lock:
        for n in ONDERDELEN:
            toestand["status"][n] = eerste[n]
            toestand["sinds"][n] = tijd()
        toestand["laatste_controle"] = tijd()
        if not eerste["provider"] and eerste["internet"]:
            toestand["provider_blokkeert_ping"] = True
    gebeurtenis("Begintoestand: " + status_tekst(eerste))
    if not eerste["provider"] and eerste["internet"]:
        gebeurtenis(f"Let op: {PROVIDER} antwoordt niet op ping terwijl internet werkt. "
                    "Die gateway blokkeert ping waarschijnlijk; let dan vooral op router/internet/dns.")
    historie.voeg_toe(eerste)

    # Open storing van voor een herstart van de container afhandelen
    open_storing = next((s for s in storingen if not s.get("eind")), None)
    if open_storing and eerste["internet"]:
        open_storing["eind"] = tijd()
        open_storing["notitie"] = "einde onbekend: monitor was gestopt of herstart"
        storingen_opslaan(storingen)
        open_storing = None
    if not eerste["internet"] and not open_storing:
        open_storing = {"begin": tijd(), "eind": None, "verloop": [tijd() + "  " + status_tekst(eerste)],
                        "notitie": "was al bezig bij start monitor"}
        storingen.append(open_storing)
        storingen_opslaan(storingen)

    status = dict(eerste)
    laatste_hartslag = time.monotonic()
    laatste_opruim = time.monotonic()
    laatste_zoek = time.monotonic()
    wan_ophalen()
    laatste_wan = time.monotonic()
    oude_logs_opruimen()

    while True:
        start = time.monotonic()
        uitslag = controle()
        historie.voeg_toe(uitslag)

        nieuw = {}
        for n in ONDERDELEN:
            if uitslag[n]:
                misluk[n] = 0
                nieuw[n] = True
            else:
                misluk[n] += 1
                nieuw[n] = False if misluk[n] >= 2 else status[n]

        veranderd = [n for n in ONDERDELEN if nieuw[n] != status[n]]
        with toestand_lock:
            toestand["laatste_controle"] = tijd()
            for n in veranderd:
                toestand["sinds"][n] = tijd()
            toestand["status"] = dict(nieuw)

        if veranderd:
            wat = ", ".join(f"{n} {'is TERUG' if nieuw[n] else 'is WEG'}" for n in veranderd)
            status = nieuw
            gebeurtenis(f"VERANDERING: {wat}.  Nu: {status_tekst(status)}")

            if not status["internet"] and not open_storing:
                begin = nu() - timedelta(seconds=INTERVAL)   # tweede mislukte controle; begin ligt eerder
                open_storing = {"begin": tijd(begin), "eind": None,
                                "verloop": [tijd() + "  " + status_tekst(status)]}
                storingen.append(open_storing)
                storingen_opslaan(storingen)
            elif open_storing:
                open_storing["verloop"].append(tijd() + "  " + status_tekst(status))
                if status["internet"]:
                    open_storing["eind"] = tijd()
                    b = datetime.strptime(open_storing["begin"], "%Y-%m-%d %H:%M:%S")
                    open_storing["duur"] = duur_tekst((nu() - b).total_seconds())
                    gebeurtenis(f"STORING VOORBIJ na {open_storing['duur']} (begonnen {open_storing['begin']}).")
                    open_storing = None
                storingen_opslaan(storingen)

        if time.monotonic() - laatste_hartslag >= 3600:
            gebeurtenis("Nog actief. " + status_tekst(status))
            laatste_hartslag = time.monotonic()
        if status["internet"] and (time.monotonic() - laatste_wan >= WAN_INTERVAL
                                   or (veranderd and "internet" in veranderd)):
            wan_ophalen()
            laatste_wan = time.monotonic()
        if time.monotonic() - laatste_zoek >= (21600 if PROVIDER else 300):
            provider_bijwerken()
            laatste_zoek = time.monotonic()
        if time.monotonic() - laatste_opruim >= 86400:
            oude_logs_opruimen()
            laatste_opruim = time.monotonic()

        time.sleep(max(0.5, INTERVAL - (time.monotonic() - start)))


# ---------------------------------------------------------------- syslog

def syslog_ontvanger():
    global PROVIDER
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", SYSLOG_POORT))
    except OSError as e:
        with toestand_lock:
            toestand["syslog"]["fout"] = f"kan UDP-poort {SYSLOG_POORT} niet openen: {e}"
        gebeurtenis(f"FOUT routerlogboek: kan UDP-poort {SYSLOG_POORT} niet openen: {e}")
        return
    with toestand_lock:
        toestand["syslog"]["actief"] = True
    gebeurtenis(f"Ontvanger routerlogboek luistert op UDP {SYSLOG_POORT}.")
    while True:
        try:
            data, van = s.recvfrom(8192)
        except OSError:
            time.sleep(1)
            continue
        tekst = data.decode("utf-8", "replace").strip("\r\n\0 ")
        tekst = re.sub(r"^<\d{1,3}>", "", tekst)
        schrijf_regel(f"router-{nu():%Y-%m-%d}.log", f"{tijd()}  {van[0]}  {tekst}")
        # Asus meldt een nieuw WAN-adres als "dhcp client: bound <ip>/<masker> via <gateway>"
        m = re.search(r"dhcp client: bound (\d+\.\d+\.\d+\.\d+)/\S+ via (\d+\.\d+\.\d+\.\d+)", tekst)
        if m:
            wan_melden(m.group(1), "routerlogboek")
            if PROVIDER_INSTELLING.lower() == "auto" and m.group(2) != PROVIDER:
                gebeurtenis(f"Gateway van de provider volgens de router: {m.group(2)}"
                            + (f" (was {PROVIDER})" if PROVIDER else ""))
                PROVIDER = m.group(2)
        with toestand_lock:
            toestand["syslog"]["laatste"] = tijd()
            toestand["syslog"]["aantal"] += 1


# ---------------------------------------------------------------- web

def lees_staart(pad, max_regels, filter_tekst=None):
    try:
        with open(pad, encoding="utf-8", errors="replace") as f:
            regels = f.read().splitlines()
    except OSError:
        return []
    if filter_tekst:
        ft = filter_tekst.lower()
        regels = [r for r in regels if ft in r.lower()]
    return regels[-max_regels:]


def historie(uren):
    grens = (nu() - timedelta(hours=uren)).strftime("%Y-%m-%dT%H:%M")
    dagen = sorted({(nu() - timedelta(hours=h)).strftime("%Y-%m-%d") for h in range(0, uren + 1)})
    uit = []
    for dag in dagen:
        for regel in lees_staart(os.path.join(LOGS, f"historie-{dag}.jsonl"), 100000):
            try:
                r = json.loads(regel)
            except ValueError:
                continue
            if r.get("m", "") >= grens:
                uit.append(r)
    h = HIST.huidig()
    if h:
        uit.append(h)
    return uit


def bestanden():
    lijst = []
    for naam in sorted(os.listdir(LOGS), reverse=True):
        pad = os.path.join(LOGS, naam)
        if os.path.isfile(pad) and not naam.endswith(".tmp"):
            lijst.append({"naam": naam, "grootte": os.path.getsize(pad)})
    return lijst


GELDIGE_NAAM = re.compile(r"^[A-Za-z0-9._-]+$")


class Web(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def stuur(self, code, inhoud, soort="application/json; charset=utf-8", extra=None):
        if isinstance(inhoud, (dict, list)):
            inhoud = json.dumps(inhoud, ensure_ascii=False)
        if isinstance(inhoud, str):
            inhoud = inhoud.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", soort)
        self.send_header("Content-Length", str(len(inhoud)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(inhoud)

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        pad = url.path

        if pad in ("/", "/index.html"):
            return self.stuur(200, PAGINA, "text/html; charset=utf-8")

        if pad == "/api/status":
            with toestand_lock:
                t = json.loads(json.dumps(toestand))
            t["uitleg"] = uitleg()
            t["onderdelen"] = ONDERDELEN
            t["nu"] = tijd()
            t["interval"] = INTERVAL
            t["open_storing"] = next((s for s in storingen if not s.get("eind")), None)
            return self.stuur(200, t)

        if pad == "/api/storingen":
            return self.stuur(200, list(reversed(storingen)))

        if pad == "/api/gebeurtenissen":
            regels = []
            for i in range(0, 7):
                dag = (nu() - timedelta(days=i)).strftime("%Y-%m-%d")
                regels = lees_staart(os.path.join(LOGS, f"netwerk-{dag}.log"), 100000) + regels
                if len(regels) >= 200:
                    break
            return self.stuur(200, list(reversed(regels[-200:])))

        if pad == "/api/historie":
            try:
                uren = max(1, min(24 * 14, int(q.get("uren", "24"))))
            except ValueError:
                uren = 24
            return self.stuur(200, {"nu": tijd(), "data": historie(uren)})

        if pad == "/api/routerlog":
            datum = q.get("datum") or nu().strftime("%Y-%m-%d")
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", datum):
                return self.stuur(400, {"fout": "ongeldige datum"})
            try:
                maxr = max(10, min(20000, int(q.get("max", "500"))))
            except ValueError:
                maxr = 500
            regels = lees_staart(os.path.join(LOGS, f"router-{datum}.log"), maxr, q.get("zoek"))
            return self.stuur(200, {"datum": datum, "regels": regels})

        if pad == "/api/bestanden":
            return self.stuur(200, bestanden())

        if pad.startswith("/bestand/"):
            naam = unquote(pad[len("/bestand/"):])
            if not GELDIGE_NAAM.match(naam):
                return self.stuur(400, {"fout": "ongeldige naam"})
            bestand = os.path.join(LOGS, naam)
            if not os.path.isfile(bestand):
                return self.stuur(404, {"fout": "niet gevonden"})
            with open(bestand, "rb") as f:
                inhoud = f.read()
            return self.stuur(200, inhoud, "text/plain; charset=utf-8",
                              {"Content-Disposition": f'attachment; filename="{naam}"'})

        return self.stuur(404, {"fout": "niet gevonden"})


PAGINA = r"""<!doctype html>
<html lang="nl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Netwerkbewaking</title>
<style>
:root{--bg:#f5f6f8;--kaart:#fff;--tekst:#1b1f24;--zacht:#5f6b7a;--lijn:#e1e5ea;
 --ok:#1f9d55;--weg:#d64545;--half:#e0a020;--geen:#c9ced6;--accent:#2f6fde}
@media (prefers-color-scheme:dark){:root{--bg:#121417;--kaart:#1b1f24;--tekst:#e6e9ed;--zacht:#97a1ad;
 --lijn:#2b3139;--ok:#3cc47a;--weg:#ef6262;--half:#e8b13a;--geen:#3a414a;--accent:#6b9cf5}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tekst);font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:20px 16px 40px}
h1{font-size:22px;margin:0 0 2px}
h2{font-size:16px;margin:0 0 10px}
.sub{color:var(--zacht);font-size:13px}
.kaart{background:var(--kaart);border:1px solid var(--lijn);border-radius:10px;padding:14px 16px;margin-top:16px}
.raster{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin-top:16px}
.tegel{background:var(--kaart);border:1px solid var(--lijn);border-radius:10px;padding:12px 14px;border-left:6px solid var(--geen)}
.tegel.ok{border-left-color:var(--ok)}.tegel.weg{border-left-color:var(--weg)}
.tegel .naam{font-weight:600;text-transform:capitalize}
.tegel .st{font-size:20px;font-weight:700;margin:2px 0}
.tegel.ok .st{color:var(--ok)}.tegel.weg .st{color:var(--weg)}
.tegel .klein{color:var(--zacht);font-size:12.5px}
.melding{padding:10px 14px;border-radius:8px;margin-top:16px;font-weight:600}
.melding.weg{background:color-mix(in srgb,var(--weg) 15%,transparent);color:var(--weg)}
.melding.ok{background:color-mix(in srgb,var(--ok) 13%,transparent);color:var(--ok)}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--lijn);vertical-align:top}
th{color:var(--zacht);font-weight:600;font-size:12.5px}
pre{margin:0;max-height:440px;overflow:auto;font:12.5px/1.4 ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-word}
.tijdlijn{display:grid;grid-template-columns:70px 1fr;gap:6px 10px;align-items:center}
.tijdlijn canvas{width:100%;height:18px;border-radius:3px;background:var(--geen);display:block}
.as{display:flex;justify-content:space-between;color:var(--zacht);font-size:12px;grid-column:2}
.legenda{display:flex;gap:14px;flex-wrap:wrap;color:var(--zacht);font-size:12.5px;margin-top:8px}
.legenda i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px}
.balk{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px}
input,select,button{font:inherit;padding:5px 8px;border:1px solid var(--lijn);border-radius:6px;background:var(--bg);color:var(--tekst)}
button{cursor:pointer}
a{color:var(--accent)}
.leeg{color:var(--zacht);font-style:italic}
details summary{cursor:pointer;color:var(--accent)}
@media (max-width:600px){th:nth-child(4),td:nth-child(4){display:none}}
</style>
</head>
<body>
<main>
<h1>Netwerkbewaking</h1>
<div class="sub" id="sub">laden...</div>
<div id="melding"></div>
<div class="raster" id="tegels"></div>

<section class="kaart">
 <h2>Tijdlijn</h2>
 <div class="balk"><select id="uren"><option value="6">6 uur</option><option value="24" selected>24 uur</option>
 <option value="72">3 dagen</option><option value="168">7 dagen</option></select></div>
 <div class="tijdlijn" id="tijdlijn"></div>
 <div class="legenda"><span><i style="background:var(--ok)"></i>werkt</span><span><i style="background:var(--half)"></i>soms mislukt</span>
 <span><i style="background:var(--weg)"></i>weg</span><span><i style="background:var(--geen)"></i>geen gegevens (monitor of NAS uit)</span></div>
</section>

<section class="kaart">
 <h2>Storingen</h2>
 <div id="storingen"></div>
</section>

<section class="kaart">
 <h2>Laatste veranderingen</h2>
 <pre id="gebeurtenissen"></pre>
</section>

<section class="kaart">
 <h2>Routerlogboek</h2>
 <div class="balk">
  <input type="date" id="datum">
  <input type="search" id="zoek" placeholder="zoeken, bijv. WAN of dhcp">
  <select id="max"><option>200</option><option selected>500</option><option>2000</option><option>20000</option></select>
  <button id="laad">Vernieuwen</button>
 </div>
 <div class="sub" id="routerinfo"></div>
 <pre id="routerlog"></pre>
</section>

<section class="kaart">
 <h2>Logbestanden downloaden</h2>
 <div id="bestanden"></div>
</section>
</main>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function j(u){const r=await fetch(u,{cache:'no-store'});return r.json();}
function kleur(n){return getComputedStyle(document.documentElement).getPropertyValue(n).trim();}

async function status(){
 try{
  const s=await j('api/status');
  $('sub').textContent=`Laatste controle ${s.laatste_controle||'-'} · elke ${s.interval} s · monitor gestart ${s.gestart}`;
  $('tegels').innerHTML=s.onderdelen.map(n=>{
   const v=s.status[n];const c=v===null?'':(v?'ok':'weg');
   return `<div class="tegel ${c}"><div class="naam">${n}</div><div class="st">${v===null?'...':(v?'Werkt':'Weg')}</div>
   <div class="klein">${esc(s.uitleg[n])}</div><div class="klein">sinds ${esc(s.sinds[n]||'-')}</div></div>`;}).join('')+
   `<div class="tegel ${s.wan.ip?'ok':''}"><div class="naam">Internetadres</div>
   <div class="st" style="font-size:17px">${esc(s.wan.ip||'onbekend')}</div>
   <div class="klein">sinds ${esc(s.wan.sinds||'-')}</div>
   <div class="klein">${s.wan.vorige?'vorige '+esc(s.wan.vorige):'gateway '+esc((s.uitleg.provider.match(/\(([^)]*)\)/)||[,'-'])[1])}</div></div>`+
   `<div class="tegel ${s.syslog.actief?'ok':'weg'}"><div class="naam">Routerlogboek</div>
   <div class="st">${s.syslog.actief?(s.syslog.aantal?'Ontvangt':'Wacht'):'Fout'}</div>
   <div class="klein">${s.syslog.fout?esc(s.syslog.fout):(s.syslog.aantal+' regels ontvangen')}</div>
   <div class="klein">laatste ${esc(s.syslog.laatste||'nog niets')}</div></div>`;
  if(s.open_storing){$('melding').innerHTML=`<div class="melding weg">Storing bezig sinds ${esc(s.open_storing.begin)}. Laat de router nog even aan staan.</div>`;}
  else if(s.status.internet){$('melding').innerHTML='';}
  if(s.provider_blokkeert_ping){$('melding').innerHTML+=`<div class="sub" style="margin-top:8px">De gateway van de provider antwoordt niet op ping; "provider Weg" kun je dan negeren.</div>`;}
 }catch(e){$('sub').textContent='Kan de monitor niet bereiken.';}
}

async function storingen(){
 const l=await j('api/storingen');
 if(!l.length){$('storingen').innerHTML='<div class="leeg">Nog geen storingen gezien.</div>';return;}
 $('storingen').innerHTML='<table><tr><th>Begin</th><th>Einde</th><th>Duur</th><th>Verloop</th></tr>'+
  l.map(s=>`<tr><td>${esc(s.begin)}</td><td>${s.eind?esc(s.eind):'<b style="color:var(--weg)">nog bezig</b>'}</td>
  <td>${esc(s.duur||(s.eind?'onbekend':''))}</td><td><details><summary>bekijk (${(s.verloop||[]).length})</summary><pre>${esc((s.verloop||[]).join('\n'))}${s.notitie?'\n('+esc(s.notitie)+')':''}</pre></details></td></tr>`).join('')+'</table>';
}

async function gebeurtenissen(){
 const l=await j('api/gebeurtenissen');
 $('gebeurtenissen').textContent=l.length?l.join('\n'):'Nog niets.';
}

async function tijdlijn(){
 const uren=+$('uren').value;const res=await j('api/historie?uren='+uren);const data=res.data;
 const per={};data.forEach(r=>per[r.m]=r);
 const namen=[['router','r'],['provider','p'],['internet','i'],['dns','d']];
 const minuten=uren*60;
 // tijden komen van de server (Nederlandse tijd), los van de klok van de browser
 const [dd,tt]=res.nu.split(' ');const [Y,M,D]=dd.split('-').map(Number);const [h,mi]=tt.split(':').map(Number);
 const nuMin=Date.UTC(Y,M-1,D,h,mi);const p=x=>String(x).padStart(2,'0');
 const sleutels=[];for(let k=minuten-1;k>=0;k--){const d=new Date(nuMin-k*60000);
  sleutels.push(`${d.getUTCFullYear()}-${p(d.getUTCMonth()+1)}-${p(d.getUTCDate())}T${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`);}
 const ok=kleur('--ok'),weg=kleur('--weg'),half=kleur('--half'),geen=kleur('--geen');
 $('tijdlijn').innerHTML=namen.map(([n])=>`<div class="sub" style="text-transform:capitalize">${n}</div><canvas data-n="${n}"></canvas>`).join('')+
  `<div class="as"><span>${sleutels[0].replace('T',' ')}</span><span>nu</span></div>`;
 document.querySelectorAll('#tijdlijn canvas').forEach(cv=>{
  const k=namen.find(x=>x[0]===cv.dataset.n)[1];
  const w=cv.clientWidth||600;cv.width=w;cv.height=18;const ctx=cv.getContext('2d');
  ctx.fillStyle=geen;ctx.fillRect(0,0,w,18);
  const bw=w/minuten;
  sleutels.forEach((s,idx)=>{const r=per[s];if(!r)return;
   const f=r[k]/r.n;ctx.fillStyle=f>=1?ok:(f<=0?weg:half);
   ctx.fillRect(Math.floor(idx*bw),0,Math.max(1,Math.ceil(bw)),18);});
 });
}

async function routerlog(){
 const d=$('datum').value,z=$('zoek').value,m=$('max').value;
 const r=await j(`api/routerlog?datum=${encodeURIComponent(d)}&max=${m}&zoek=${encodeURIComponent(z)}`);
 $('routerinfo').textContent=`${r.regels.length} regels${z?' met "'+z+'"':''} op ${r.datum} (nieuwste onderaan)`;
 $('routerlog').textContent=r.regels.length?r.regels.join('\n'):'Geen regels. Staat de Externe logserver in de router op het IP-adres van de NAS, poort 514?';
 const pre=$('routerlog');pre.scrollTop=pre.scrollHeight;
}

async function bestanden(){
 const l=await j('api/bestanden');
 $('bestanden').innerHTML=l.length?'<table><tr><th>Bestand</th><th>Grootte</th></tr>'+
  l.map(b=>`<tr><td><a href="bestand/${encodeURIComponent(b.naam)}">${esc(b.naam)}</a></td><td>${(b.grootte/1024).toFixed(1)} kB</td></tr>`).join('')+'</table>':'<div class="leeg">Nog geen bestanden.</div>';
}

const vandaag=new Date();$('datum').value=`${vandaag.getFullYear()}-${String(vandaag.getMonth()+1).padStart(2,'0')}-${String(vandaag.getDate()).padStart(2,'0')}`;
$('laad').onclick=routerlog;$('zoek').onkeydown=e=>{if(e.key==='Enter')routerlog();};
$('datum').onchange=routerlog;$('max').onchange=routerlog;$('uren').onchange=tijdlijn;
window.addEventListener('resize',tijdlijn);
function alles(){status();storingen();gebeurtenissen();tijdlijn();bestanden();}
alles();routerlog();
setInterval(()=>{status();gebeurtenissen();},5000);
setInterval(()=>{storingen();tijdlijn();bestanden();},30000);
</script>
</body>
</html>
"""


def main():
    threading.Thread(target=monitor, daemon=True, name="monitor").start()
    threading.Thread(target=syslog_ontvanger, daemon=True, name="syslog").start()
    server = ThreadingHTTPServer(("0.0.0.0", WEB_POORT), Web)
    print(f"{tijd()}  Webpagina op poort {WEB_POORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
