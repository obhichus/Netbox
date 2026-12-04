#!/usr/bin/env python3
"""
Komunikační matice z pravidel firewallů a její porovnání s maticí.

Jeden soubor, tři způsoby spuštění:

  1. Na NetBox serveru z příkazové řádky (jen standardní knihovna Pythonu):

     # pravidla z IP Fabricu (API) -> matice z firewallů, zároveň uložit surová data
     python3 fw_matice.py matice --ipf --uloz-json pravidla-22443e66.json --out fw-matice.csv

     # totéž bez IP Fabricu, z dříve uloženého JSONu nebo exportu tabulky z UI IP Fabricu (CSV)
     python3 fw_matice.py matice --pravidla pravidla-22443e66.json --out fw-matice.csv

     # porovnání naší matice s pravidly
     python3 fw_matice.py porovnej --matice matice-demo2.csv --pravidla pravidla-22443e66.json \
         --out porovnani.csv --navic pravidla-navic.csv

  2. Jako NetBox Script (Customization -> Scripts -> "Matice z firewallů"):
     nahrát soubor s pravidly (a matici), výsledné CSV je ve výstupu skriptu.

  3. Pro test bez čehokoli: `python3 fw_matice.py test` spustí vestavěné kontroly.

Vstupní pravidla (`--pravidla`, lze opakovat):
  * JSON uložený tímto skriptem (`--uloz-json`) nebo `push_ipf_data.py`, odpověď API IP Fabricu
    (`{"data": [...]}`) nebo prostý seznam řádků tabulky,
  * CSV export tabulky Security -> ACL / Zone firewall z UI IP Fabricu,
  * CSV ve vlastním formátu (vzor `fw-pravidla-vzor.csv`): firewall, politika, pravidlo, poradi,
    akce, zdroj, cil, protokol, port, aktivni. Ve zdroji a cíli mohou být adresy, sítě, rozsahy
    `a.b.c.d-e.f.g.h`, `any` nebo jména objektů; objekty se rozbalí ze souboru `--objekty`
    (CSV `jmeno,hodnota`, skupina = víc řádků se stejným jménem, hodnota může být jiný objekt).

Matice (`--matice`) má formát ostatních skriptů: name,src,dst,proto,port,expected.

Co porovnání umí a co ne: bez simulace cesty nevíme, přes který firewall provoz jde. Proto se
řádek matice vyhodnotí na každém firewallu zvlášť (první shodné pravidlo v pořadí politiky)
a výsledek říká, zda ho některý firewall konkrétním pravidlem povoluje nebo zakazuje.
Skutečnou cestu ověřuje `commatrix_check.py` / `commatrix_v2.py` (simulace v IP Fabricu).
"""

import argparse
import csv
import http.cookiejar
import io
import ipaddress
import json
import os
import re
import sys
import urllib.error
import urllib.request

TABULKY_PRAVIDEL = ["security/acl", "security/zone-firewall/policies"]
TABULKA_NAT = "security/nat44"
SLOUPCE_PRAVIDEL = [
    "id", "sn", "hostname", "siteName", "policyName", "ruleName", "ruleNumber", "ruleId",
    "action", "active", "ipSrc", "ipDst", "ipProtocol", "srcPorts", "dstPorts",
    "tcpDst", "udpDst", "l4Dst", "interfaceInZone", "interfaceOutZone", "description",
]
SLOUPCE_NAT = [
    "id", "sn", "hostname", "siteName", "policyName", "ruleName", "ruleNumber", "action",
    "active", "ipSrc", "ipDst", "natIpSrc", "natIpDst", "dstPorts", "natL4Dst",
]

POVOLUJE = {"allow", "permit", "accept", "pass", "trust"}
ZAKAZUJE = {"deny", "drop", "reject", "discard", "block"}
OBECNE = {"", "any", "all", "*", "0.0.0.0/0", "::/0", "0.0.0.0", "any4", "any-ipv4", "none"}
PROTOKOLY = {"6": "tcp", "17": "udp", "1": "icmp", "tcp": "tcp", "udp": "udp", "icmp": "icmp",
             "icmpv4": "icmp", "ip": None, "ipv4": None, "any": None, "all": None, "": None}
CELA_SIT = ipaddress.ip_network("0.0.0.0/0")
VSECHNY_PORTY = (0, 65535)

# Aliasy hlaviček: klíč = normalizovaná hlavička (malá písmena, bez mezer, _ a -).
ALIASY = {
    "hostname": "firewall", "firewall": "firewall", "device": "firewall", "zarizeni": "firewall",
    "prvek": "firewall", "gateway": "firewall",
    "sitename": "lokalita", "site": "lokalita", "lokalita": "lokalita",
    "policyname": "politika", "policy": "politika", "politika": "politika", "acl": "politika",
    "aclname": "politika", "rulebase": "politika", "package": "politika",
    "rulename": "pravidlo", "rule": "pravidlo", "pravidlo": "pravidlo", "name": "pravidlo",
    "rulenumber": "poradi", "rulenamenumeric": "poradi_alt", "seq": "poradi", "sequence": "poradi",
    "poradi": "poradi", "position": "poradi", "id": "id", "ruleid": "ruleid",
    "action": "akce", "akce": "akce",
    "active": "aktivni", "aktivni": "aktivni", "enabled": "aktivni", "disabled": "neaktivni",
    "ipsrc": "zdroj", "src": "zdroj", "srcip": "zdroj", "source": "zdroj", "sourceip": "zdroj",
    "sourceaddress": "zdroj", "srcaddr": "zdroj", "zdroj": "zdroj",
    "ipdst": "cil", "dst": "cil", "dstip": "cil", "destination": "cil", "destinationip": "cil",
    "destinationaddress": "cil", "dstaddr": "cil", "cil": "cil",
    "ipprotocol": "protokol", "protocol": "protokol", "proto": "protokol", "protokol": "protokol",
    "dstports": "port", "dstport": "port", "port": "port", "ports": "port",
    "destinationport": "port", "destinationports": "port", "service": "port", "sluzba": "port",
    "tcpdst": "tcpdst", "udpdst": "udpdst", "l4dst": "l4dst",
    "description": "popis", "comment": "popis", "popis": "popis",
    "natipdst": "natcil", "natipsrc": "natzdroj",
}


# ───────────────────────────── pomocné převody ─────────────────────────────

def seznam(hodnota):
    """Hodnotu (list, text s oddělovači) převede na seznam neprázdných textů."""
    if hodnota is None:
        return []
    if isinstance(hodnota, (list, tuple, set)):
        vysledek = []
        for x in hodnota:
            vysledek.extend(seznam(x))
        return vysledek
    if isinstance(hodnota, dict):
        # některé sloupce IP Fabricu vrací {"value": ...}
        return seznam(hodnota.get("value") or hodnota.get("name"))
    text = str(hodnota).strip()
    if not text:
        return []
    return [p for p in re.split(r"[,;\s]+", text) if p]


def site_z_textu(text):
    """'10.0.0.0/24', '10.0.0.1', '10.0.0.1-10.0.0.9', 'any' -> seznam IPv4 sítí.

    Vrací None, pokud text není adresa (jméno objektu), [] pro IPv6 (ignoruje se).
    """
    t = text.strip().lower()
    if t in OBECNE:
        return [CELA_SIT]
    if t.startswith("host:"):
        t = t[5:]
    try:
        if "-" in t:
            zacatek, _, konec = t.partition("-")
            a = ipaddress.ip_address(zacatek.strip())
            b = ipaddress.ip_address(konec.strip())
            if a.version != 4 or b.version != 4:
                return []
            return list(ipaddress.summarize_address_range(a, b))
        if " " in t:  # 10.0.0.0 255.255.255.0
            adresa, maska = t.split(None, 1)
            t = f"{adresa}/{maska}"
        sit = ipaddress.ip_network(t, strict=False)
        return [sit] if sit.version == 4 else []
    except ValueError:
        return None


def proto_z_textu(text):
    t = str(text).strip().lower()
    if t in PROTOKOLY:
        return PROTOKOLY[t] or "*"
    if t.isdigit():
        return t
    return t  # např. 'esp', 'gre', 'ospf' – necháme jak je


def porty_z_textu(text):
    """'22', '1024-65535', 'tcp/443', 'eq 22', 'any' -> seznam (proto|None, od, do)."""
    vysledek = []
    for p in seznam(text):
        t = p.lower().strip()
        proto = None
        m = re.match(r"^(tcp|udp)[/:_-]?(.*)$", t)
        if m and m.group(2):
            proto, t = m.group(1), m.group(2)
        t = t.replace("eq", "").strip()
        if t in ("any", "*", "", "0-65535", "1-65535", "all"):
            vysledek.append((proto, 0, 65535))
            continue
        if "-" in t:
            a, _, b = t.partition("-")
            if a.strip().isdigit() and b.strip().isdigit():
                vysledek.append((proto, int(a), int(b)))
            continue
        if t.isdigit():
            vysledek.append((proto, int(t), int(t)))
    return vysledek


def pravda(hodnota, vychozi=True):
    if hodnota is None or hodnota == "":
        return vychozi
    if isinstance(hodnota, bool):
        return hodnota
    return str(hodnota).strip().lower() in ("1", "true", "yes", "ano", "y", "enabled", "active")


def akce_z_textu(text):
    t = str(text or "").strip().lower()
    if t in POVOLUJE:
        return "allow"
    if t in ZAKAZUJE:
        return "deny"
    return None


# ───────────────────────────── objekty ─────────────────────────────

class Objekty:
    """Pojmenované objekty a skupiny (adresy) rozbalené na sítě, s ochranou proti cyklu."""

    def __init__(self):
        self.definice = {}

    def nacti_csv(self, text):
        for r in csv.DictReader(io.StringIO(text)):
            klice = {normalizuj(k): v for k, v in r.items() if k}
            jmeno = (klice.get("jmeno") or klice.get("name") or "").strip()
            hodnota = klice.get("hodnota") or klice.get("value") or klice.get("member") or ""
            if jmeno:
                self.definice.setdefault(jmeno.lower(), []).extend(seznam(hodnota))

    def nacti_ipf(self, radky):
        """Řádky tabulky security/object-groups z IP Fabricu (name, value)."""
        for r in radky:
            jmeno = str(r.get("name") or "").strip()
            if jmeno:
                self.definice.setdefault(jmeno.lower(), []).extend(seznam(r.get("value")))

    def rozbal(self, polozky, nerozbalene, _cesta=()):
        site = []
        for p in polozky:
            s = site_z_textu(p)
            if s is not None:
                site.extend(s)
                continue
            klic = p.lower()
            if klic in _cesta:  # skupina obsahuje sama sebe
                continue
            if klic in self.definice:
                site.extend(self.rozbal(self.definice[klic], nerozbalene, _cesta + (klic,)))
            else:
                nerozbalene.add(p)
        return site


# ───────────────────────────── pravidla ─────────────────────────────

class Pravidlo:
    __slots__ = ("firewall", "lokalita", "politika", "nazev", "poradi", "akce", "aktivni",
                 "zdroj", "cil", "protokoly", "porty", "tabulka", "popis", "nerozbalene",
                 "zdroj_text", "cil_text", "port_text", "proto_text", "zdroj_jmena", "cil_jmena")

    def siroke_zdroj(self):
        return any(s.prefixlen == 0 for s in self.zdroj)

    def siroke_cil(self):
        return any(s.prefixlen == 0 for s in self.cil)

    def konkretni(self):
        return (not self.siroke_zdroj() and not self.siroke_cil()
                and bool(self.zdroj) and bool(self.cil))

    def oznaceni(self):
        return " · ".join(x for x in (self.firewall, self.politika, self.nazev) if x)

    def shoduje(self, src, dst, proto, port):
        if not any(src in s for s in self.zdroj):
            return False
        if not any(dst in s for s in self.cil):
            return False
        if "*" not in self.protokoly and proto not in self.protokoly:
            return False
        if proto in ("tcp", "udp") and self.porty:
            for p, od, do in self.porty:
                if (p is None or p == proto) and od <= port <= do:
                    return True
            return False
        return True


def normalizuj(hlavicka):
    return re.sub(r"[\s_\-./]+", "", str(hlavicka or "").strip().lower())


def sjednot_radek(r):
    """Řádek z libovolného zdroje převede na slovník s klíči z ALIASY."""
    vysledek = {}
    for k, v in r.items():
        cil = ALIASY.get(normalizuj(k))
        if cil and (cil not in vysledek or vysledek[cil] in (None, "", [])):
            vysledek[cil] = v
    return vysledek


def preved_pravidlo(r, tabulka, objekty, poradi_v_souboru):
    s = sjednot_radek(r)
    p = Pravidlo()
    p.firewall = str(s.get("firewall") or "").strip() or "?"
    p.lokalita = str(s.get("lokalita") or "").strip()
    p.politika = str(s.get("politika") or "").strip()
    p.nazev = str(s.get("pravidlo") or s.get("ruleid") or "").strip()
    p.popis = str(s.get("popis") or "").strip()
    p.tabulka = tabulka
    poradi = s.get("poradi")
    if poradi in (None, "") or not str(poradi).strip().lstrip("-").isdigit():
        poradi = s.get("poradi_alt")
    try:
        p.poradi = int(str(poradi).strip())
    except (TypeError, ValueError):
        p.poradi = poradi_v_souboru
    p.akce = akce_z_textu(s.get("akce"))
    if "neaktivni" in s:
        p.aktivni = not pravda(s.get("neaktivni"), False)
    else:
        p.aktivni = pravda(s.get("aktivni"), True)
    p.nerozbalene = set()
    zdroj = seznam(s.get("zdroj")) or ["any"]
    cil = seznam(s.get("cil")) or ["any"]
    p.zdroj_text, p.cil_text = zdroj, cil
    p.zdroj = objekty.rozbal(zdroj, p.nerozbalene)
    p.cil = objekty.rozbal(cil, p.nerozbalene)
    p.zdroj_jmena = [x for x in zdroj if x in p.nerozbalene]
    p.cil_jmena = [x for x in cil if x in p.nerozbalene]
    protokoly = {proto_z_textu(x) for x in seznam(s.get("protokol"))} or {"*"}
    p.porty = []
    for klic, proto in (("port", None), ("l4dst", None), ("tcpdst", "tcp"), ("udpdst", "udp")):
        for pr, od, do in porty_z_textu(s.get(klic)):
            p.porty.append((pr or proto, od, do))
    # protokol nesený portem (tcp/443) doplní protokoly; bez uvedeného protokolu je jediný
    z_portu = {pr for pr, _, _ in p.porty if pr}
    if z_portu:
        protokoly = z_portu if protokoly == {"*"} else (protokoly | z_portu)
    p.protokoly = protokoly
    p.porty = sorted(set(p.porty), key=lambda x: (x[0] or "", x[1], x[2]))
    if any(od == 0 and do == 65535 for _, od, do in p.porty):
        p.porty = [x for x in p.porty if not (x[1] == 0 and x[2] == 65535)] or []
    p.proto_text = sorted(protokoly)
    p.port_text = [format_port(x) for x in p.porty]
    return p


def format_port(x):
    pr, od, do = x
    text = str(od) if od == do else f"{od}-{do}"
    return f"{pr}/{text}" if pr else text


def text_strany(site, jmena):
    casti = ([text_site(site)] if site else []) + list(jmena)
    return " ".join(casti) or "-"


def text_site(site):
    if not site:
        return "-"
    return " ".join("any" if s.prefixlen == 0 else
                    (str(s.network_address) if s.prefixlen == 32 else str(s)) for s in site)


# ───────────────────────────── načítání vstupů ─────────────────────────────

def nacti_soubor(cesta_nebo_text, jmeno="", objekty=None):
    """Vrátí (pravidla_radky [(tabulka, radek)], nat_radky, objekty_radky)."""
    text = cesta_nebo_text
    if os.path.exists(str(cesta_nebo_text)) and len(str(cesta_nebo_text)) < 4096:
        jmeno = jmeno or str(cesta_nebo_text)
        with open(cesta_nebo_text, encoding="utf-8-sig") as f:
            text = f.read()
    pravidla, nat, obj = [], [], []
    druh = rozpoznej_format(text)
    if druh in PARSERY:
        zdroj = f"{druh}:{os.path.basename(jmeno) or 'konfigurace'}"
        return [(zdroj, r) for r in PARSERY[druh](text, jmeno)], nat, obj
    if druh == "json":
        data = json.loads(text)
        if isinstance(data, list):
            pravidla += [(jmeno or "json", r) for r in data]
        elif "data" in data and isinstance(data["data"], list):
            pravidla += [(jmeno or "json", r) for r in data["data"]]
        else:
            for tabulka, radky in data.items():
                if isinstance(radky, dict):
                    radky = radky.get("data", [])
                if not isinstance(radky, list):
                    continue
                if "nat" in tabulka:
                    nat += radky
                elif "object-groups" in tabulka or tabulka == "objekty":
                    obj += radky
                else:
                    pravidla += [(tabulka, r) for r in radky]
    else:
        dialekt = csv.Sniffer().sniff(text[:4096], delimiters=",;\t") if text.strip() else csv.excel
        radky = list(csv.DictReader(io.StringIO(text), dialect=dialekt))
        hlavicky = {normalizuj(h) for h in (radky[0].keys() if radky else [])}
        if "natipdst" in hlavicky:
            nat += radky
        else:
            pravidla += [(os.path.basename(jmeno) or "csv", r) for r in radky]
    return pravidla, nat, obj


def nacti_bajty(obsah, jmeno=""):
    """Soubor jako bajty: ZIP (víc konfigurací najednou) nebo jeden textový soubor."""
    import zipfile
    if obsah[:2] == b"PK":
        pravidla, nat, obj = [], [], []
        with zipfile.ZipFile(io.BytesIO(obsah)) as z:
            for clen in z.namelist():
                if clen.endswith("/") or os.path.basename(clen).startswith("."):
                    continue
                p, n, o = nacti_bajty(z.read(clen), clen)
                pravidla += p
                nat += n
                obj += o
        return pravidla, nat, obj
    try:
        text = obsah.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = obsah.decode("cp1250", errors="replace")
    return nacti_soubor(text, jmeno)


def nacti_cestu(cesta):
    """Soubor, ZIP nebo adresář (všechny soubory v něm, i v podadresářích)."""
    if os.path.isdir(cesta):
        pravidla, nat, obj = [], [], []
        for koren, _, soubory in os.walk(cesta):
            for jmeno in sorted(soubory):
                if jmeno.startswith("."):
                    continue
                p, n, o = nacti_cestu(os.path.join(koren, jmeno))
                pravidla += p
                nat += n
                obj += o
        return pravidla, nat, obj
    with open(cesta, "rb") as f:
        return nacti_bajty(f.read(), cesta)


def sestav_pravidla(zdroje_radku, objekty):
    pravidla = []
    for i, (tabulka, r) in enumerate(zdroje_radku):
        pravidla.append(preved_pravidlo(r, tabulka, objekty, i))
    return pravidla


class NatPravidlo:
    __slots__ = ("firewall", "nazev", "zdroj", "cil", "novy_cil")


def sestav_nat(radky):
    """Z NAT tabulky vezme překlady cíle (DNAT): původní cíl -> nový cíl."""
    vysledek = []
    for r in radky:
        s = sjednot_radek(r)
        if not pravda(s.get("aktivni"), True):
            continue
        novy = []
        for t in seznam(s.get("natcil")):
            novy.extend(site_z_textu(t) or [])
        cil = []
        for t in seznam(s.get("cil")):
            cil.extend(site_z_textu(t) or [])
        if not novy or not cil or any(c.prefixlen == 0 for c in cil):
            continue
        n = NatPravidlo()
        n.firewall = str(s.get("firewall") or "?")
        n.nazev = " · ".join(str(x) for x in (s.get("politika"), s.get("pravidlo")) if x)
        n.zdroj = []
        for t in seznam(s.get("zdroj")) or ["any"]:
            n.zdroj.extend(site_z_textu(t) or [])
        n.cil, n.novy_cil = cil, novy
        vysledek.append(n)
    return vysledek


def prelozit_cil(nat, src, dst):
    """Vrátí seznam (nová_adresa, popis) pro cíl, který NAT překládá."""
    vysledek = []
    for n in nat:
        if not any(src in s for s in n.zdroj):
            continue
        for c in n.cil:
            if dst in c:
                novy = n.novy_cil[0]
                if c.num_addresses == novy.num_addresses and c.num_addresses > 1:
                    adresa = novy.network_address + (int(dst) - int(c.network_address))
                else:
                    adresa = novy.network_address if novy.prefixlen == 32 else next(novy.hosts(), novy.network_address)
                vysledek.append((adresa, f"NAT {n.firewall} {n.nazev}".strip()))
                break
    return vysledek


# ───────────────────────────── čtečky konfigurací firewallů ─────────────────────────────
#
# Každá čtečka vrátí řádky ve vlastním formátu (firewall, politika, pravidlo, poradi, akce,
# zdroj, cil, protokol, port, aktivni, popis). Objekty a skupiny rozbalí sama, v rámci
# jednoho souboru (jména objektů na různých firewallech se mohou krýt). Co rozbalit nejde
# (FQDN, geo, dynamické skupiny), zůstane jako jméno a ve výstupu je ve sloupci
# nerozbalene_objekty.

def _rozsah_portu(text):
    """'80', '1000-2000', '1000 2000' -> 'od-do' nebo None."""
    t = str(text).strip()
    if not t:
        return None
    t = t.replace(" ", "-")
    if t.isdigit() or re.match(r"^\d+-\d+$", t):
        return t
    return None


# --- Fortinet (FortiGate, `show full-configuration` nebo záloha konfigurace) ---

FORTI_SLUZBY = {  # nejčastější předdefinované služby pro případ, že chybí v exportu
    "ALL": ["*"], "ALL_TCP": ["tcp/1-65535"], "ALL_UDP": ["udp/1-65535"], "ALL_ICMP": ["icmp"],
    "PING": ["icmp"], "HTTP": ["tcp/80"], "HTTPS": ["tcp/443"], "SSH": ["tcp/22"],
    "TELNET": ["tcp/23"], "DNS": ["tcp/53", "udp/53"], "NTP": ["tcp/123", "udp/123"],
    "SNMP": ["tcp/161-162", "udp/161-162"], "SYSLOG": ["udp/514"], "SMTP": ["tcp/25"],
    "SMTPS": ["tcp/465"], "FTP": ["tcp/21"], "TFTP": ["udp/69"], "RDP": ["tcp/3389"],
    "LDAP": ["tcp/389"], "LDAP_UDP": ["udp/389"], "LDAPS": ["tcp/636"], "KERBEROS": ["tcp/88", "udp/88"],
    "SAMBA": ["tcp/139"], "SMB": ["tcp/445"], "RADIUS": ["udp/1812", "udp/1813"],
    "BGP": ["tcp/179"], "DHCP": ["udp/67-68"], "MS-SQL": ["tcp/1433", "tcp/1434"],
    "MYSQL": ["tcp/3306"], "IMAP": ["tcp/143"], "IMAPS": ["tcp/993"], "POP3": ["tcp/110"],
    "POP3S": ["tcp/995"], "TRACEROUTE": ["udp/33434-33535"], "WINS": ["tcp/1512", "udp/1512"],
}


def _forti_strom(text):
    """Konfigurace FortiOS -> strom {"set": {k: [hodnoty]}, "config": {jmeno: blok}},
    blok = {"set": {...}, "edits": {jmeno: uzel}, "poradi": [jmena]}."""
    import shlex
    koren = {"set": {}, "config": {}}
    zasobnik = [koren]
    for radek in text.splitlines():
        r = radek.strip()
        if not r or r.startswith("#"):
            continue
        try:
            slova = shlex.split(r, posix=True)
        except ValueError:
            slova = r.split()
        if not slova:
            continue
        prikaz = slova[0]
        vrchol = zasobnik[-1]
        if prikaz == "config":
            jmeno = " ".join(slova[1:])
            cil = vrchol.setdefault("config", {})
            blok = cil.setdefault(jmeno, {"set": {}, "edits": {}, "poradi": [], "config": {}})
            zasobnik.append(blok)
        elif prikaz == "edit":
            jmeno = " ".join(slova[1:])
            if "edits" not in vrchol:
                continue
            if jmeno not in vrchol["edits"]:
                vrchol["edits"][jmeno] = {"set": {}, "config": {}}
                vrchol["poradi"].append(jmeno)
            zasobnik.append(vrchol["edits"][jmeno])
        elif prikaz == "set" and len(slova) >= 2:
            vrchol.setdefault("set", {})[slova[1]] = slova[2:]
        elif prikaz == "unset" and len(slova) >= 2:
            vrchol.setdefault("set", {}).pop(slova[1], None)
        elif prikaz in ("next", "end"):
            if len(zasobnik) > 1:
                zasobnik.pop()
    return koren


def _forti_kontexty(koren):
    """Vrátí [(vdom|None, uzel s config firewall ...)]."""
    vdomy = []
    for jmeno, uzel in koren.get("config", {}).get("vdom", {}).get("edits", {}).items():
        if "firewall policy" in uzel.get("config", {}):
            vdomy.append((jmeno, uzel))
    return vdomy or [(None, koren)]


def parsuj_fortinet(text, jmeno_souboru=""):
    koren = _forti_strom(text)
    hostname = None
    for blok in (koren, *[u for u in koren.get("config", {}).get("global", {}).get("edits", {}).values()]):
        g = blok.get("config", {}).get("system global", {}).get("set", {})
        if g.get("hostname"):
            hostname = g["hostname"][0]
    glob = koren.get("config", {}).get("global", koren)
    hostname = hostname or (glob.get("config", {}).get("system global", {}).get("set", {}).get("hostname") or [None])[0]
    hostname = hostname or os.path.splitext(os.path.basename(jmeno_souboru))[0] or "fortigate"

    radky = []
    for vdom, uzel in _forti_kontexty(koren):
        cfg = uzel.get("config", {})
        obj = Objekty()
        obj.definice["all"] = ["0.0.0.0/0"]
        for e_jmeno, e in cfg.get("firewall address", {}).get("edits", {}).items():
            st = e.get("set", {})
            typ = (st.get("type") or ["ipmask"])[0]
            if typ == "iprange":
                obj.definice[e_jmeno.lower()] = [f"{st.get('start-ip', ['?'])[0]}-{st.get('end-ip', ['?'])[0]}"]
            elif "subnet" in st:
                adr = st["subnet"]
                obj.definice[e_jmeno.lower()] = [f"{adr[0]}/{adr[1]}" if len(adr) > 1 else adr[0]]
            # fqdn, geography, dynamic: nerozbalitelné, zůstanou jménem
        for e_jmeno, e in cfg.get("firewall addrgrp", {}).get("edits", {}).items():
            obj.definice[e_jmeno.lower()] = e.get("set", {}).get("member", [])

        sluzby = {k.lower(): v for k, v in FORTI_SLUZBY.items()}
        for e_jmeno, e in cfg.get("firewall service custom", {}).get("edits", {}).items():
            st = e.get("set", {})
            porty = []
            proto = (st.get("protocol") or ["TCP/UDP/SCTP"])[0].upper()
            if proto in ("ICMP", "ICMP6"):
                porty.append("icmp")
            elif proto == "IP":
                cislo = (st.get("protocol-number") or ["0"])[0]
                porty.append("*" if cislo in ("0", "") else f"ip/{cislo}")
            else:
                for klic, pr in (("tcp-portrange", "tcp"), ("udp-portrange", "udp")):
                    for rozsah in st.get(klic, []):
                        cil_porty = rozsah.split(":")[0]  # dst[:src]
                        porty.append(f"{pr}/{cil_porty}")
            sluzby[e_jmeno.lower()] = porty or ["*"]
        skupiny = {k.lower(): e.get("set", {}).get("member", [])
                   for k, e in cfg.get("firewall service group", {}).get("edits", {}).items()}

        def rozbal_sluzby(jmena, cesta=()):
            vysledek, nezname = [], []
            for j in jmena:
                k = j.lower()
                if k in cesta:
                    continue
                if k in sluzby:
                    vysledek += sluzby[k]
                elif k in skupiny:
                    v, n = rozbal_sluzby(skupiny[k], cesta + (k,))
                    vysledek += v
                    nezname += n
                else:
                    nezname.append(j)
            return vysledek, nezname

        politiky = cfg.get("firewall policy", {})
        for poradi, pid in enumerate(politiky.get("poradi", [])):
            st = politiky["edits"][pid].get("set", {})
            nerozbalene = set()
            zdroj = obj.rozbal(st.get("srcaddr", ["all"]), nerozbalene)
            cil = obj.rozbal(st.get("dstaddr", ["all"]), nerozbalene)
            sluzby_pr, nezname = rozbal_sluzby(st.get("service", ["ALL"]))
            protokoly, porty = set(), []
            for s in sluzby_pr:
                if s == "*":
                    protokoly.add("*")
                elif s == "icmp":
                    protokoly.add("icmp")
                elif s.startswith("ip/"):
                    protokoly.add(s[3:])
                else:
                    porty.append(s)
            if "*" in protokoly:
                protokoly, porty = {"*"}, []
            elif porty:
                protokoly |= {p.split("/")[0] for p in porty}
            popis = []
            if (st.get("srcaddr-negate") or ["disable"])[0] == "enable":
                popis.append("POZOR: negovaný zdroj")
            if (st.get("dstaddr-negate") or ["disable"])[0] == "enable":
                popis.append("POZOR: negovaný cíl")
            if nezname:
                popis.append("neznámé služby: " + " ".join(nezname))
            if st.get("internet-service") and st["internet-service"][0] == "enable":
                popis.append("cíl je Internet Service")
            if st.get("comments"):
                popis.append(" ".join(st["comments"]))
            rozhrani = " ".join(st.get("srcintf", [])) + " -> " + " ".join(st.get("dstintf", []))
            radky.append({
                "firewall": hostname, "lokalita": vdom or "",
                "politika": rozhrani,
                "pravidlo": f"{pid}" + (f" {st['name'][0]}" if st.get("name") else ""),
                # FortiGate vyhodnocuje pravidla v pořadí výpisu, ne podle ID, a jedním seznamem
                "poradi": poradi + 1, "akce": (st.get("action") or ["deny"])[0],
                "aktivni": (st.get("status") or ["enable"])[0] != "disable",
                "zdroj": [str(s) for s in zdroj] + sorted(n for n in nerozbalene
                                                           if n in st.get("srcaddr", [])),
                "cil": [str(s) for s in cil] + sorted(n for n in nerozbalene
                                                      if n in st.get("dstaddr", [])),
                "protokol": sorted(protokoly) if protokoly else ["*"],
                "port": porty, "popis": "; ".join(popis),
            })
    return radky


# --- Palo Alto (PAN-OS / Panorama, XML export running-config) ---

PA_SLUZBY = {"service-http": ["tcp/80", "tcp/8080"], "service-https": ["tcp/443"], "any": ["*"]}


def parsuj_paloalto(text, jmeno_souboru=""):
    import xml.etree.ElementTree as ET
    koren = ET.fromstring(text)
    if koren.tag != "config":
        nalez = koren.find(".//config")
        koren = nalez if nalez is not None else koren

    def cleny(el, cesta):
        if el is None:
            return []
        uzel = el.find(cesta)
        if uzel is None:
            return []
        return [m.text.strip() for m in uzel.findall("member") if m.text]

    def nacti_objekty(kontejnery):
        obj = Objekty()
        obj.definice["any"] = ["0.0.0.0/0"]
        sluzby = {k: list(v) for k, v in PA_SLUZBY.items()}
        skupiny = {}
        for k in kontejnery:
            if k is None:
                continue
            for e in k.findall("./address/entry"):
                jmeno = e.get("name", "").lower()
                for tag in ("ip-netmask", "ip-range"):
                    h = e.findtext(tag)
                    if h:
                        obj.definice[jmeno] = [h.strip()]
            for e in k.findall("./address-group/entry"):
                obj.definice[e.get("name", "").lower()] = cleny(e, "static")
            for e in k.findall("./service/entry"):
                porty = []
                for pr in ("tcp", "udp"):
                    h = e.findtext(f"protocol/{pr}/port")
                    if h:
                        porty += [f"{pr}/{p.strip()}" for p in h.split(",") if p.strip()]
                sluzby[e.get("name", "").lower()] = porty or ["*"]
            for e in k.findall("./service-group/entry"):
                skupiny[e.get("name", "").lower()] = cleny(e, "members")
        return obj, sluzby, skupiny

    def rozbal_sluzby(jmena, sluzby, skupiny, cesta=()):
        vysledek, nezname = [], []
        for j in jmena:
            k = j.lower()
            if k in cesta:
                continue
            if k == "application-default":
                vysledek.append("*")
                nezname.append("application-default")
            elif k in sluzby:
                vysledek += sluzby[k]
            elif k in skupiny:
                v, n = rozbal_sluzby(skupiny[k], sluzby, skupiny, cesta + (k,))
                vysledek += v
                nezname += n
            else:
                nezname.append(j)
        return vysledek, nezname

    sdilene = koren.find("./shared")
    hostname = (koren.findtext(".//deviceconfig/system/hostname") or
                os.path.splitext(os.path.basename(jmeno_souboru))[0] or "paloalto")
    # kontexty: vsys na firewallu, device-group na Panoramě
    kontexty = []
    for dev in koren.findall("./devices/entry"):
        for vsys in dev.findall("./vsys/entry"):
            kontexty.append((vsys.get("name"), vsys, [vsys.find("./rulebase")]))
        for dg in dev.findall("./device-group/entry"):
            kontexty.append((dg.get("name"), dg, [dg.find("./pre-rulebase"), dg.find("./post-rulebase")]))
    if sdilene is not None and (sdilene.find("./pre-rulebase") is not None):
        kontexty.insert(0, ("shared", sdilene, [sdilene.find("./pre-rulebase")]))

    radky = []
    for jmeno_ctx, ctx, rulebases in kontexty:
        obj, sluzby, skupiny = nacti_objekty([sdilene, ctx])
        poradi = 0
        for rb in rulebases:
            if rb is None:
                continue
            for e in rb.findall("./security/rules/entry"):
                poradi += 1
                nerozbalene = set()
                src = cleny(e, "source") or ["any"]
                dst = cleny(e, "destination") or ["any"]
                zdroj = obj.rozbal(src, nerozbalene)
                cil = obj.rozbal(dst, nerozbalene)
                sl, nezname = rozbal_sluzby(cleny(e, "service") or ["any"], sluzby, skupiny)
                protokoly, porty = set(), []
                for s in sl:
                    if s == "*":
                        protokoly.add("*")
                    else:
                        porty.append(s)
                if "*" in protokoly:
                    protokoly, porty = {"*"}, []
                popis = []
                aplikace = cleny(e, "application")
                if aplikace and aplikace != ["any"]:
                    popis.append("aplikace: " + " ".join(aplikace))
                if (e.findtext("negate-source") or "no") == "yes":
                    popis.append("POZOR: negovaný zdroj")
                if (e.findtext("negate-destination") or "no") == "yes":
                    popis.append("POZOR: negovaný cíl")
                if nezname:
                    popis.append("služby: " + " ".join(nezname))
                if e.findtext("description"):
                    popis.append(e.findtext("description").strip())
                radky.append({
                    "firewall": hostname, "lokalita": jmeno_ctx or "",
                    "politika": " ".join(cleny(e, "from")) + " -> " + " ".join(cleny(e, "to")),
                    "pravidlo": e.get("name", ""), "poradi": poradi,
                    "akce": e.findtext("action") or "allow",
                    "aktivni": (e.findtext("disabled") or "no") != "yes",
                    "zdroj": [str(s) for s in zdroj] + sorted(n for n in nerozbalene if n in src),
                    "cil": [str(s) for s in cil] + sorted(n for n in nerozbalene if n in dst),
                    "protokol": sorted(protokoly) if protokoly else ["*"],
                    "port": porty, "popis": "; ".join(popis),
                    })
    return radky


# --- Cisco IOS / IOS-XE / NX-OS (ACL z running-config) ---

CISCO_PORTY = {
    "ftp-data": 20, "ftp": 21, "ssh": 22, "telnet": 23, "smtp": 25, "tacacs": 49, "domain": 53,
    "bootps": 67, "bootpc": 68, "tftp": 69, "www": 80, "http": 80, "pop3": 110, "sunrpc": 111,
    "ntp": 123, "netbios-ns": 137, "netbios-dgm": 138, "netbios-ss": 139, "imap": 143,
    "snmp": 161, "snmptrap": 162, "bgp": 179, "ldap": 389, "https": 443, "isakmp": 500,
    "syslog": 514, "lpd": 515, "cmd": 514, "klogin": 543, "kshell": 544, "rip": 520,
    "non500-isakmp": 4500, "echo": 7, "discard": 9, "daytime": 13, "chargen": 19,
    "time": 37, "whois": 43, "finger": 79, "gopher": 70, "hostname": 101, "ident": 113,
    "nntp": 119, "irc": 194, "pim-auto-rp": 496, "talk": 517, "uucp": 540, "exec": 512,
    "login": 513, "biff": 512, "who": 513, "mobile-ip": 434, "xdmcp": 177, "dnsix": 195,
    "drip": 3949, "tacacs-ds": 65, "radius": 1812, "radius-acct": 1813,
}
CISCO_OPER = {"eq", "gt", "lt", "neq", "range"}
CISCO_KONEC = {"log", "log-input", "established", "fragments", "precedence", "dscp", "tos",
               "time-range", "ttl", "option", "reflect", "match-all", "match-any", "ack", "fin",
               "psh", "rst", "syn", "urg", "echo", "echo-reply", "unreachable", "packet-too-big",
               "time-exceeded", "ttl-exceeded", "redirect", "traceroute"}


def _wildcard_na_sit(adresa, wildcard):
    try:
        w = int(ipaddress.ip_address(wildcard))
        maska = (~w) & 0xFFFFFFFF
        bity = bin(maska).count("1")
        if maska != ((0xFFFFFFFF << (32 - bity)) & 0xFFFFFFFF):
            return None  # nesouvislá wildcard maska
        return f"{adresa}/{bity}"
    except ValueError:
        return None


def _cisco_port(slova, i, proto):
    """Přečte port od pozice i, vrátí (seznam 'proto/od-do', nové i)."""
    if i >= len(slova) or slova[i] not in CISCO_OPER:
        return [], i
    oper = slova[i]
    i += 1

    def cislo(t):
        if t.isdigit():
            return int(t)
        return CISCO_PORTY.get(t.lower())
    if oper == "range" and i + 1 < len(slova):
        a, b = cislo(slova[i]), cislo(slova[i + 1])
        return ([f"{proto}/{a}-{b}"] if a is not None and b is not None else []), i + 2
    hodnoty = []
    while i < len(slova) and (slova[i].isdigit() or slova[i].lower() in CISCO_PORTY) \
            and slova[i] not in CISCO_KONEC:
        hodnoty.append(cislo(slova[i]))
        i += 1
        if oper in ("gt", "lt"):
            break
    if oper == "gt":
        return [f"{proto}/{hodnoty[0] + 1}-65535"], i
    if oper == "lt":
        return [f"{proto}/1-{hodnoty[0] - 1}"], i
    if oper == "neq":
        return [f"{proto}/1-65535"], i  # zjednodušení: neq = skoro vše
    return [f"{proto}/{h}" for h in hodnoty], i


def _cisco_adresa(slova, i):
    """Vrátí (seznam textů adres/jmen objektů, nové i)."""
    if i >= len(slova):
        return ["any"], i
    t = slova[i]
    if t == "any":
        return ["any"], i + 1
    if t == "host" and i + 1 < len(slova):
        return [slova[i + 1]], i + 2
    if t in ("object-group", "addrgroup") and i + 1 < len(slova):
        return [slova[i + 1]], i + 2
    if "/" in t:
        return [t], i + 1
    if i + 1 < len(slova) and re.match(r"^\d+\.\d+\.\d+\.\d+$", slova[i + 1]):
        sit = _wildcard_na_sit(t, slova[i + 1])
        return [sit or f"{t}#{slova[i + 1]}"], i + 2
    return [t], i + 1


def _cisco_radek_ace(slova, standardni):
    """'permit tcp host a any eq 22' -> dict nebo None."""
    if not slova or slova[0] not in ("permit", "deny"):
        return None
    akce = slova[0]
    if standardni:
        zdroj, _ = _cisco_adresa(slova, 1)
        return {"akce": akce, "zdroj": zdroj, "cil": ["any"], "protokol": ["*"], "port": []}
    if len(slova) < 2:
        return None
    proto = slova[1].lower()
    i = 2
    if proto == "object-group" and len(slova) > 2:  # servisní object-group (IOS-XE)
        proto = "og:" + slova[2]
        i = 3
    zdroj, i = _cisco_adresa(slova, i)
    porty_zdroj, i = _cisco_port(slova, i, proto)
    cil, i = _cisco_adresa(slova, i)
    porty, i = _cisco_port(slova, i, proto)
    protokol = {"ip": "*", "ipv4": "*"}.get(proto, proto)
    return {"akce": akce, "zdroj": zdroj, "cil": cil, "protokol": [protokol], "port": porty}


def parsuj_cisco(text, jmeno_souboru=""):
    hostname = None
    obj = Objekty()
    acl = {}          # jméno -> [(poradi, dict)]
    standardni = {}
    pouzite = {}      # jméno ACL -> [rozhraní směr]
    aktualni = None   # ("acl", jmeno) | ("og", jmeno) | ("if", jmeno)
    poradi = 0
    for radek in text.splitlines():
        if not radek.strip() or radek.strip().startswith("!"):
            if not radek.strip().startswith("!") or not radek.startswith(" "):
                aktualni = None if not radek.startswith(" ") else aktualni
            continue
        odsazeno = radek[:1] in (" ", "\t")
        slova = radek.split()
        if not odsazeno:
            aktualni = None
            if slova[0] == "hostname" and len(slova) > 1:
                hostname = slova[1]
            elif slova[:2] == ["ip", "access-list"] and len(slova) >= 3:
                if slova[2] in ("extended", "standard") and len(slova) >= 4:
                    aktualni = ("acl", slova[3])
                    standardni[slova[3]] = slova[2] == "standard"
                    acl.setdefault(slova[3], [])
                elif slova[2] not in ("logging", "log-update", "role-based"):
                    aktualni = ("acl", slova[2])  # NX-OS: ip access-list JMENO
                    standardni.setdefault(slova[2], False)
                    acl.setdefault(slova[2], [])
            elif slova[0] == "access-list" and len(slova) >= 4 and slova[1].isdigit():
                cislo = int(slova[1])
                std = cislo < 100 or 1300 <= cislo <= 1999
                standardni[slova[1]] = std
                zbytek = slova[2:]
                if zbytek and zbytek[0] == "dynamic":
                    continue
                ace = _cisco_radek_ace(zbytek, std)
                if ace:
                    poradi += 1
                    acl.setdefault(slova[1], []).append((poradi, ace))
            elif slova[:2] == ["object-group", "network"] and len(slova) >= 3:
                aktualni = ("og", slova[2])
                obj.definice.setdefault(slova[2].lower(), [])
            elif slova[0] == "interface" and len(slova) > 1:
                aktualni = ("if", slova[1])
            elif slova[0] == "line" and len(slova) > 1:
                aktualni = ("if", "line " + " ".join(slova[1:]))
            continue
        if not aktualni:
            continue
        druh, jmeno = aktualni
        if druh == "acl":
            if slova[0] == "remark":
                continue
            seq = None
            if slova[0].isdigit():
                seq = int(slova[0])
                slova = slova[1:]
            ace = _cisco_radek_ace(slova, standardni.get(jmeno, False))
            if ace:
                poradi += 1
                acl[jmeno].append((seq if seq is not None else poradi, ace))
        elif druh == "og":
            if slova[0] == "host" and len(slova) > 1:
                obj.definice[jmeno.lower()].append(slova[1])
            elif slova[0] == "range" and len(slova) > 2:
                obj.definice[jmeno.lower()].append(f"{slova[1]}-{slova[2]}")
            elif slova[0] == "group-object" and len(slova) > 1:
                obj.definice[jmeno.lower()].append(slova[1])
            elif slova[0] == "description":
                pass
            elif len(slova) >= 2 and re.match(r"^\d+\.\d+\.\d+\.\d+$", slova[1]):
                obj.definice[jmeno.lower()].append(f"{slova[0]}/{slova[1]}")  # síť + maska
            else:
                obj.definice[jmeno.lower()].append(slova[0])
        elif druh == "if":
            # ip access-group JMENO in|out, access-class JMENO in, ip port access-group (NX-OS)
            if "access-group" in slova or slova[0] == "access-class":
                k = slova.index("access-group") if "access-group" in slova else 0
                if k + 1 < len(slova):
                    smer = slova[k + 2] if k + 2 < len(slova) else ""
                    pouzite.setdefault(slova[k + 1], []).append(f"{jmeno} {smer}".strip())

    hostname = hostname or os.path.splitext(os.path.basename(jmeno_souboru))[0] or "cisco"
    nekde_pouzito = bool(pouzite)
    radky = []
    for jmeno, polozky in acl.items():
        rozhrani = pouzite.get(jmeno, [])
        jen_linky = bool(rozhrani) and all(r.startswith("line ") for r in rozhrani)
        for seq, ace in sorted(polozky, key=lambda x: x[0]):
            nerozbalene = set()
            zdroj = obj.rozbal(ace["zdroj"], nerozbalene)
            cil = obj.rozbal(ace["cil"], nerozbalene)
            popis = []
            if jen_linky:
                popis.append("jen přístup na samotný prvek (" + ", ".join(rozhrani)
                             + "), do průchozí matice se nepočítá")
            elif rozhrani:
                popis.append("na " + ", ".join(rozhrani))
            elif nekde_pouzito:
                popis.append("ACL není na rozhraní ani lince (route-map, NAT, nepoužité?)")
            if any(p.startswith("og:") for p in ace["protokol"]):
                popis.append("servisní object-group nerozbalena")
            radky.append({
                "firewall": hostname, "lokalita": "", "politika": jmeno, "pravidlo": str(seq),
                "poradi": seq, "akce": ace["akce"],
                "aktivni": (bool(rozhrani) or not nekde_pouzito) and not jen_linky,
                "zdroj": [str(s) for s in zdroj] + sorted(n for n in nerozbalene if n in ace["zdroj"]),
                "cil": [str(s) for s in cil] + sorted(n for n in nerozbalene if n in ace["cil"]),
                "protokol": [p if not p.startswith("og:") else "*" for p in ace["protokol"]],
                "port": ace["port"], "popis": "; ".join(popis),
            })
    return radky


def rozpoznej_format(text):
    zacatek = text.lstrip()[:200]
    if zacatek.startswith("<"):
        return "paloalto"
    if zacatek[:1] in ("{", "["):
        return "json"
    if re.search(r"^\s*config firewall policy\s*$", text, re.M):
        return "fortinet"
    if re.search(r"^(ip access-list |access-list \d+ )", text, re.M):
        return "cisco"
    return "csv"


PARSERY = {"fortinet": parsuj_fortinet, "paloalto": parsuj_paloalto, "cisco": parsuj_cisco}


# ───────────────────────────── IP Fabric API ─────────────────────────────

class IPFabric:
    """Klient IP Fabric API: API token (X-API-Token) nebo jméno a heslo (cookie)."""

    def __init__(self, url, token=None, user=None, password=None, verify=True, timeout=180):
        """verify: True, False, nebo cesta k CA souboru (interní certifikační autorita)."""
        import ssl
        self.base = url.rstrip("/")
        self.timeout = timeout
        self.token = token
        handlers = [urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())]
        if verify is False:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        elif isinstance(verify, str) and os.path.exists(verify):
            handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=verify)))
        self.opener = urllib.request.build_opener(*handlers)
        if not token:
            st, telo = self.raw("POST", "/api/auth/login", {"username": user, "password": password})
            if st not in (200, 201):
                raise RuntimeError(f"Přihlášení k IP Fabricu selhalo (HTTP {st}).")

    def raw(self, metoda, cesta, telo=None):
        h = {"Content-Type": "application/json"}
        if self.token:
            h["X-API-Token"] = self.token
        data = json.dumps(telo).encode("utf-8") if telo is not None else None
        req = urllib.request.Request(f"{self.base}{cesta}", data=data, headers=h, method=metoda)
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            try:
                return e.code, e.read().decode("utf-8")
            except Exception:
                return e.code, ""

    def platne_sloupce(self, tabulka, snapshot):
        st, telo = self.raw("POST", f"/api/tables/{tabulka}", {
            "columns": ["NEEXISTUJE"], "snapshot": snapshot,
            "pagination": {"limit": 1, "start": 0}})
        m = re.search(r"Expected (.+?), received", telo or "", re.S)
        if st != 422 or not m:
            return None
        return [c.strip().strip("'") for c in m.group(1).split("|")]

    def tabulka(self, tabulka, sloupce, snapshot, po=1000):
        platne = self.platne_sloupce(tabulka, snapshot)
        if platne is None:
            return None
        sloupce = [c for c in sloupce if c in platne]
        radky, start = [], 0
        while True:
            st, telo = self.raw("POST", f"/api/tables/{tabulka}", {
                "columns": sloupce, "snapshot": snapshot,
                "pagination": {"limit": po, "start": start}})
            if st != 200:
                raise RuntimeError(f"{tabulka}: HTTP {st} {telo[:200]}")
            odpoved = json.loads(telo)
            data = odpoved.get("data", [])
            radky += data
            celkem = odpoved.get("_meta", {}).get("count") or 0
            start += po
            if not data or start >= celkem:
                return radky


def stahni_z_ipf(ipf, snapshot, log=print):
    vysledek = {"_snapshot": snapshot}
    for tabulka in TABULKY_PRAVIDEL:
        radky = ipf.tabulka(tabulka, SLOUPCE_PRAVIDEL, snapshot)
        log(f"{tabulka}: " + ("nedostupná" if radky is None else f"{len(radky)} řádků"))
        vysledek[tabulka] = radky or []
    radky = ipf.tabulka(TABULKA_NAT, SLOUPCE_NAT, snapshot)
    log(f"{TABULKA_NAT}: " + ("nedostupná" if radky is None else f"{len(radky)} řádků"))
    vysledek[TABULKA_NAT] = radky or []
    return vysledek


CA_HOSTITEL = "/opt/netbox-offline/env/ca-bundle.crt"
CA_KONTEJNER = "/etc/netbox-ca/ca-bundle.crt"


def _overeni(verify, ca, vychozi_ca):
    """IPF_VERIFY=false vypne kontrolu certifikátu; jinak CA z IPF_CA nebo z instalace."""
    if str(verify or "").strip().lower() in ("0", "false", "no", "ne"):
        return False
    for cesta in (ca, vychozi_ca):
        if cesta and os.path.exists(cesta):
            return cesta
    return True


def nacti_env(cesta):
    """KEY=VALUE přímo ze souboru, bez shellu (heslo obsahuje $ a *)."""
    hodnoty = {}
    try:
        with open(cesta, encoding="utf-8") as f:
            for radek in f:
                radek = radek.strip()
                if not radek or radek.startswith("#") or "=" not in radek:
                    continue
                k, _, v = radek.partition("=")
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                hodnoty[k.strip()] = v
    except FileNotFoundError:
        pass
    return hodnoty


# ───────────────────────────── výstupy ─────────────────────────────

SLOUPCE_MATICE_FW = ["firewall", "lokalita", "politika", "pravidlo", "poradi", "akce", "zdroj", "cil",
                     "protokol", "port", "typ", "nerozbalene_objekty", "popis", "zdroj_dat"]


def matice_z_pravidel(pravidla, jen_aktivni=True, rozbalit=False, max_kombinaci=200):
    """Pravidla -> řádky matice z firewallů (seřazené podle firewallu, politiky a pořadí)."""
    radky = []
    for p in sorted(pravidla, key=lambda x: (x.firewall, x.politika, x.poradi)):
        if jen_aktivni and not p.aktivni:
            continue
        typ = "nerozbaleny objekt" if not p.zdroj or not p.cil else "konkretni" if p.konkretni() else (
            "siroke (zdroj i cil any)" if p.siroke_zdroj() and p.siroke_cil()
            else "siroke (zdroj any)" if p.siroke_zdroj() else "siroke (cil any)")
        if not p.akce:
            typ += ", akce nerozpoznana"
        zaklad = {
            "firewall": p.firewall, "lokalita": p.lokalita, "politika": p.politika,
            "pravidlo": p.nazev, "poradi": p.poradi, "akce": p.akce or "?",
            "protokol": " ".join(p.proto_text).replace("*", "any"),
            "port": " ".join(p.port_text) or "any", "typ": typ,
            "nerozbalene_objekty": " ".join(sorted(p.nerozbalene)), "popis": p.popis,
            "zdroj_dat": p.tabulka,
        }
        kombinaci = len(p.zdroj) * len(p.cil)
        if rozbalit and 1 < kombinaci <= max_kombinaci:
            for z in p.zdroj:
                for c in p.cil:
                    radky.append(dict(zaklad, zdroj=text_site([z]), cil=text_site([c])))
        else:
            radky.append(dict(zaklad, zdroj=text_strany(p.zdroj, p.zdroj_jmena),
                              cil=text_strany(p.cil, p.cil_jmena)))
    return radky


def zastupce(sit):
    if sit.prefixlen >= 31:
        return sit.network_address
    return next(sit.hosts())


def matice_pro_simulaci(pravidla):
    """Konkrétní pravidla -> formát name,src,dst,proto,port,expected (pro commatrix_check)."""
    radky, videno = [], set()
    for p in sorted(pravidla, key=lambda x: (x.firewall, x.politika, x.poradi)):
        if not p.aktivni or not p.akce or not p.konkretni():
            continue
        protos = [x for x in p.protokoly if x in ("tcp", "udp", "icmp")]
        for proto in protos or []:
            if proto == "icmp":
                porty = [0]
            else:
                porty = [od for pr, od, do in p.porty if pr in (None, proto) and od > 0]
            for port in porty[:5]:
                for z in p.zdroj[:5]:
                    for c in p.cil[:5]:
                        src, dst = zastupce(z), zastupce(c)
                        if src == dst:
                            continue
                        klic = (src, dst, proto, port, p.akce)
                        if klic in videno:
                            continue
                        videno.add(klic)
                        radky.append({"name": p.oznaceni()[:120], "src": str(src), "dst": str(dst),
                                      "proto": proto, "port": port, "expected": p.akce})
    return radky


# ───────────────────────────── porovnání ─────────────────────────────

V_OK = "OK"
V_SIROKE = "POVOLENO JEN SIROKYM PRAVIDLEM"
V_ZAKAZANO = "ZAKAZANO PRAVIDLEM"
V_BEZ = "BEZ PRAVIDLA"
V_PORUSENI = "POVOLENO, MA BYT ZAKAZANO"
V_ROZPOR = "FIREWALLY SE NESHODUJI"
V_CHYBA = "CHYBA RADKU MATICE"

VYSVETLENI = {
    V_OK: "pravidla odpovídají matici",
    V_SIROKE: "provoz projde jen díky pravidlu se zdrojem nebo cílem any; v matici je, chybí konkrétní pravidlo",
    V_ZAKAZANO: "matice povoluje, firewall má konkrétní zakazující pravidlo (nebo jen zákaz any)",
    V_BEZ: "matice povoluje, na žádném firewallu není pravidlo, které by se shodovalo",
    V_PORUSENI: "matice zakazuje, firewall má povolující pravidlo",
    V_ROZPOR: "jeden firewall povoluje, jiný konkrétně zakazuje; rozhodne cesta (simulace)",
    V_CHYBA: "řádek matice nejde přečíst (adresa, protokol nebo port)",
}


def prvni_shoda_po_firewallech(pravidla_podle_politiky, src, dst, proto, port):
    """Pro každou (firewall, politika) vrátí první shodné aktivní pravidlo."""
    shody = []
    for klic, seznam_pravidel in pravidla_podle_politiky.items():
        for p in seznam_pravidel:
            if p.akce and p.shoduje(src, dst, proto, port):
                shody.append(p)
                break
    return shody


def roztrid(pravidla):
    podle = {}
    for p in pravidla:
        if p.aktivni:
            podle.setdefault((p.firewall, p.lokalita, p.politika), []).append(p)
    for v in podle.values():
        v.sort(key=lambda x: x.poradi)
    return podle


def vyhodnot(ocekavano, shody):
    konkretni = [p for p in shody if p.konkretni()]
    povol_k = [p for p in konkretni if p.akce == "allow"]
    zakaz_k = [p for p in konkretni if p.akce == "deny"]
    povol_s = [p for p in shody if not p.konkretni() and p.akce == "allow"]
    zakaz_s = [p for p in shody if not p.konkretni() and p.akce == "deny"]
    if ocekavano == "allow":
        if povol_k and zakaz_k:
            return V_ROZPOR
        if povol_k:
            return V_OK
        if zakaz_k:
            return V_ZAKAZANO
        if povol_s:
            return V_SIROKE
        if zakaz_s:
            return V_ZAKAZANO
        return V_BEZ
    # ocekavano deny
    if povol_k or povol_s:
        return V_PORUSENI
    return V_OK


def porovnej(matice_radky, pravidla, nat=()):
    podle = roztrid(pravidla)
    vystup = []
    pouzita = set()
    for r in matice_radky:
        s = {normalizuj(k): (v or "").strip() for k, v in r.items() if k}
        zaklad = {"name": s.get("name", ""), "src": s.get("src", ""), "dst": s.get("dst", ""),
                  "proto": s.get("proto", ""), "port": s.get("port", ""),
                  "expected": s.get("expected", "").lower()}
        try:
            src = ipaddress.ip_address(zaklad["src"])
            dst = ipaddress.ip_address(zaklad["dst"])
            proto = proto_z_textu(zaklad["proto"])
            port = int(zaklad["port"] or 0)
            ocekavano = akce_z_textu(zaklad["expected"])
            if ocekavano is None or proto == "*":
                raise ValueError
        except ValueError:
            vystup.append(dict(zaklad, verdikt=V_CHYBA, povoluje="", zakazuje="", poznamka=""))
            continue
        shody = prvni_shoda_po_firewallech(podle, src, dst, proto, port)
        poznamka = []
        for nova, popis in prelozit_cil(nat, src, dst):
            dalsi = prvni_shoda_po_firewallech(podle, src, nova, proto, port)
            shody += [p for p in dalsi if p not in shody]
            poznamka.append(f"{popis}: {dst} -> {nova}")
        verdikt = vyhodnot(ocekavano, shody)
        for p in shody:
            pouzita.add(id(p))

        def popis(p):
            return p.oznaceni() + ("" if p.konkretni() else " [any]")
        vystup.append(dict(
            zaklad, verdikt=verdikt,
            povoluje=" | ".join(popis(p) for p in shody if p.akce == "allow"),
            zakazuje=" | ".join(popis(p) for p in shody if p.akce == "deny"),
            poznamka="; ".join(poznamka)))
    navic = [p for p in pravidla
             if p.aktivni and p.akce == "allow" and p.konkretni() and id(p) not in pouzita]
    return vystup, navic


# ───────────────────────────── CLI ─────────────────────────────

def zapis_csv(cesta, radky, sloupce):
    f = open(cesta, "w", encoding="utf-8", newline="") if cesta != "-" else sys.stdout
    w = csv.DictWriter(f, fieldnames=sloupce, extrasaction="ignore")
    w.writeheader()
    w.writerows(radky)
    if f is not sys.stdout:
        f.close()


def nacti_vstupy(args, log=print):
    objekty = Objekty()
    for cesta in args.objekty or []:
        with open(cesta, encoding="utf-8-sig") as f:
            objekty.nacti_csv(f.read())
    radky, nat_radky = [], []
    if args.ipf:
        env = nacti_env(args.env)
        url = env.get("IPF_URL") or os.environ.get("IPF_URL")
        token = env.get("IPF_TOKEN") or os.environ.get("IPF_TOKEN")
        user = env.get("IPF_USER") or os.environ.get("IPF_USER")
        heslo = env.get("IPF_PASS") or os.environ.get("IPF_PASS")
        if not url or not (token or (user and heslo)):
            raise SystemExit(f"V {args.env} chybí IPF_URL a IPF_TOKEN nebo IPF_USER + IPF_PASS.")
        verify = _overeni(env.get("IPF_VERIFY") or os.environ.get("IPF_VERIFY"),
                          env.get("IPF_CA") or os.environ.get("IPF_CA"), CA_HOSTITEL)
        ipf = IPFabric(url, token=token, user=user, password=heslo, verify=verify)
        snapshot = args.snapshot or env.get("IPF_SNAPSHOT") or "$last"
        log(f"IP Fabric {url}, snímek {snapshot}")
        data = stahni_z_ipf(ipf, snapshot, log)
        if args.uloz_json:
            with open(args.uloz_json, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            log(f"surová data uložena do {args.uloz_json}")
        p, n, o = nacti_soubor(json.dumps(data), "ipf")
        radky += p
        nat_radky += n
    for cesta in args.pravidla or []:
        p, n, o = nacti_cestu(cesta)
        objekty.nacti_ipf(o)
        radky += p
        nat_radky += n
        log(f"{cesta}: {len(p)} pravidel, {len(n)} NAT")
    if not radky:
        raise SystemExit("Žádná pravidla. Zadej --pravidla SOUBOR nebo --ipf.")
    pravidla = sestav_pravidla(radky, objekty)
    return pravidla, sestav_nat(nat_radky)


def souhrn_pravidel(pravidla, log=print):
    aktivni = [p for p in pravidla if p.aktivni]
    konkretni = [p for p in aktivni if p.konkretni()]
    nerozbalene = set()
    for p in pravidla:
        nerozbalene |= p.nerozbalene
    log(f"pravidel {len(pravidla)}, aktivních {len(aktivni)}, konkrétních (zdroj i cíl ne any) "
        f"{len(konkretni)}, firewallů {len({p.firewall for p in pravidla})}")
    if nerozbalene:
        ukazka = ", ".join(sorted(nerozbalene)[:10])
        log(f"POZOR: {len(nerozbalene)} objektů nejde rozbalit (chybí v --objekty): {ukazka}")


def hlavni(argv=None):
    ap = argparse.ArgumentParser(description="Komunikační matice z pravidel firewallů.")
    sub = ap.add_subparsers(dest="prikaz", required=True)

    def spolecne(p):
        p.add_argument("--pravidla", action="append", help="pravidla: JSON/CSV z IP Fabricu, vlastní CSV, konfigurace Fortinet/Palo Alto/Cisco, ZIP nebo adresář (lze opakovat)")
        p.add_argument("--objekty", action="append", help="CSV jmeno,hodnota s objekty a skupinami")
        p.add_argument("--ipf", action="store_true", help="stáhnout pravidla z IP Fabric API")
        p.add_argument("--env", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "ipf.env"))
        p.add_argument("--snapshot", help="ID snímku IP Fabricu (výchozí IPF_SNAPSHOT nebo $last)")
        p.add_argument("--uloz-json", help="uložit stažená surová data pro offline použití")

    m = sub.add_parser("matice", help="pravidla -> matice z firewallů")
    spolecne(m)
    m.add_argument("--out", default="fw-matice.csv")
    m.add_argument("--rozbalit", action="store_true", help="řádek pro každou dvojici zdroj × cíl")
    m.add_argument("--i-neaktivni", action="store_true", help="zahrnout i neaktivní pravidla")
    m.add_argument("--pro-simulaci", help="navíc zapsat konkrétní pravidla ve formátu matice "
                                          "(name,src,dst,proto,port,expected) pro commatrix_check.py")

    c = sub.add_parser("porovnej", help="porovnat matici s pravidly")
    spolecne(c)
    c.add_argument("--matice", required=True)
    c.add_argument("--out", default="porovnani.csv")
    c.add_argument("--navic", help="CSV s konkrétními povolujícími pravidly, která matice nepokrývá")

    sub.add_parser("test", help="vestavěné kontroly bez vstupních souborů")
    args = ap.parse_args(argv)

    if args.prikaz == "test":
        return samotest()

    pravidla, nat = nacti_vstupy(args)
    souhrn_pravidel(pravidla)

    if args.prikaz == "matice":
        radky = matice_z_pravidel(pravidla, jen_aktivni=not args.i_neaktivni, rozbalit=args.rozbalit)
        zapis_csv(args.out, radky, SLOUPCE_MATICE_FW)
        print(f"matice z firewallů: {len(radky)} řádků -> {args.out}")
        if args.pro_simulaci:
            sim = matice_pro_simulaci(pravidla)
            zapis_csv(args.pro_simulaci, sim, ["name", "src", "dst", "proto", "port", "expected"])
            print(f"pro simulaci: {len(sim)} řádků -> {args.pro_simulaci}")
        return 0

    with open(args.matice, encoding="utf-8-sig") as f:
        matice = list(csv.DictReader(f))
    vystup, navic = porovnej(matice, pravidla, nat)
    zapis_csv(args.out, vystup, ["name", "src", "dst", "proto", "port", "expected", "verdikt",
                                 "povoluje", "zakazuje", "poznamka"])
    pocty = {}
    for r in vystup:
        pocty[r["verdikt"]] = pocty.get(r["verdikt"], 0) + 1
    print(f"\nřádků matice {len(vystup)}:")
    for v, n in sorted(pocty.items(), key=lambda x: -x[1]):
        print(f"  {n:>5}×  {v:<32} {VYSVETLENI[v]}")
    print(f"porovnání -> {args.out}")
    if args.navic:
        zapis_csv(args.navic, matice_z_pravidel(navic), SLOUPCE_MATICE_FW)
        print(f"konkrétních povolení, která matice nepokrývá: {len(navic)} -> {args.navic}")
    return 1 if any(v not in (V_OK,) for v in pocty) else 0


# ───────────────────────────── samotest ─────────────────────────────

_TEST_PRAVIDLA = {
    "security/acl": [
        {"hostname": "FW1", "siteName": "L35", "policyName": "inside", "ruleName": "ssh-sprava",
         "ruleNumber": 10, "action": "permit", "active": True, "ipSrc": ["10.39.255.0/24"],
         "ipDst": ["10.35.255.192/28"], "ipProtocol": ["tcp"], "dstPorts": ["22"]},
        {"hostname": "FW1", "siteName": "L35", "policyName": "inside", "ruleName": "telnet-zakaz",
         "ruleNumber": 20, "action": "deny", "active": True, "ipSrc": ["10.39.255.0/24"],
         "ipDst": ["10.35.0.0/16"], "ipProtocol": ["tcp"], "dstPorts": ["23"]},
        {"hostname": "FW1", "siteName": "L35", "policyName": "inside", "ruleName": "web-ven",
         "ruleNumber": 30, "action": "permit", "active": True, "ipSrc": ["0.0.0.0/0"],
         "ipDst": ["10.35.1.10-10.35.1.11"], "ipProtocol": ["tcp"], "dstPorts": ["443"]},
        {"hostname": "FW1", "siteName": "L35", "policyName": "inside", "ruleName": "vypnute",
         "ruleNumber": 40, "action": "permit", "active": False, "ipSrc": ["10.1.1.1"],
         "ipDst": ["10.2.2.2"], "ipProtocol": ["udp"], "dstPorts": ["53"]},
        {"hostname": "FW1", "siteName": "L35", "policyName": "inside", "ruleName": "cleanup",
         "ruleNumber": 999, "action": "deny", "active": True, "ipSrc": ["0.0.0.0/0"],
         "ipDst": ["0.0.0.0/0"], "ipProtocol": [], "dstPorts": []},
    ],
    "security/zone-firewall/policies": [
        {"hostname": "FW2", "siteName": "L48", "policyName": "trust->dmz", "ruleName": "ntp",
         "ruleNumber": 1, "action": "allow", "active": True, "ipSrc": ["10.48.139.0/24"],
         "ipDst": ["10.48.1.1"], "ipProtocol": ["udp"], "dstPorts": ["123"]},
        {"hostname": "FW2", "siteName": "L48", "policyName": "trust->dmz", "ruleName": "nepouzite",
         "ruleNumber": 2, "action": "allow", "active": True, "ipSrc": ["10.48.5.5"],
         "ipDst": ["10.48.6.6"], "ipProtocol": ["tcp"], "dstPorts": ["8080"]},
    ],
    "security/nat44": [
        {"hostname": "FW2", "policyName": "dnat", "ruleName": "pub-ntp", "active": True,
         "ipSrc": ["0.0.0.0/0"], "ipDst": ["192.0.2.10"], "natIpDst": ["10.48.1.1"]},
    ],
}

_TEST_MATICE = """name,src,dst,proto,port,expected
SSH sprava,10.39.255.1,10.35.255.194,tcp,22,allow
Telnet zakazan,10.39.255.1,10.35.255.194,tcp,23,deny
Web na server,10.200.0.1,10.35.1.11,tcp,443,allow
SSH bez pravidla,10.77.0.1,10.78.0.1,tcp,22,allow
SNMP zakazan,10.39.255.1,10.35.255.194,udp,161,deny
NTP pres NAT,10.48.139.136,192.0.2.10,udp,123,allow
Spatny radek,neni-ip,10.0.0.1,tcp,22,allow
"""

_TEST_VLASTNI = """firewall;politika;pravidlo;poradi;akce;zdroj;cil;protokol;port;aktivni
FW3;out;r1;1;accept;SPRAVA;SERVERY;tcp;22 443;ano
FW3;out;r2;2;drop;any;any;;;ano
"""
_TEST_OBJEKTY = """jmeno,hodnota
SPRAVA,10.39.255.1
SPRAVA,10.39.255.2
SERVERY,WEB
SERVERY,10.9.9.0/30
WEB,10.8.8.8
SERVERY,SERVERY
"""


def samotest():
    chyby = []

    def ocekavej(podminka, text):
        print(("  ok   " if podminka else "  CHYBA ") + text)
        if not podminka:
            chyby.append(text)

    print("načtení IP Fabric JSON")
    p, n, o = nacti_soubor(json.dumps(_TEST_PRAVIDLA), "test")
    obj = Objekty()
    pravidla = sestav_pravidla(p, obj)
    nat = sestav_nat(n)
    ocekavej(len(pravidla) == 7, f"7 pravidel (je {len(pravidla)})")
    ocekavej(len(nat) == 1, "1 NAT pravidlo")
    web = [x for x in pravidla if x.nazev == "web-ven"][0]
    ocekavej(text_site(web.cil) == "10.35.1.10/31", f"rozsah -> síť ({text_site(web.cil)})")
    ocekavej(not web.konkretni(), "zdroj 0.0.0.0/0 = široké pravidlo")

    print("matice z pravidel")
    m = matice_z_pravidel(pravidla)
    ocekavej(len(m) == 6, f"6 aktivních řádků (je {len(m)})")
    ocekavej(m[0]["firewall"] == "FW1" and m[0]["pravidlo"] == "ssh-sprava", "seřazeno podle pořadí")
    sim = matice_pro_simulaci(pravidla)
    ocekavej({r["dst"] for r in sim} == {"10.35.255.193", "10.35.0.1", "10.48.1.1", "10.48.6.6"},
             f"formát pro simulaci ({sorted(r['dst'] for r in sim)})")

    print("porovnání s maticí")
    vystup, navic = porovnej(list(csv.DictReader(io.StringIO(_TEST_MATICE))), pravidla, nat)
    v = {r["name"]: r["verdikt"] for r in vystup}
    ocekavej(v["SSH sprava"] == V_OK, f"SSH povoleno konkrétním pravidlem ({v['SSH sprava']})")
    ocekavej(v["Telnet zakazan"] == V_OK, f"telnet zakázán ({v['Telnet zakazan']})")
    ocekavej(v["Web na server"] == V_SIROKE, f"web jen přes any ({v['Web na server']})")
    ocekavej(v["SSH bez pravidla"] == V_ZAKAZANO, f"jen cleanup deny any ({v['SSH bez pravidla']})")
    ocekavej(v["SNMP zakazan"] == V_OK, f"SNMP zakázán cleanupem ({v['SNMP zakazan']})")
    ocekavej(v["NTP pres NAT"] == V_OK, f"NTP přes DNAT ({v['NTP pres NAT']})")
    ocekavej(v["Spatny radek"] == V_CHYBA, "chybný řádek")
    ocekavej([x.nazev for x in navic] == ["nepouzite"], f"pravidla navíc ({[x.nazev for x in navic]})")

    print("vlastní CSV s objekty a skupinami")
    obj = Objekty()
    obj.nacti_csv(_TEST_OBJEKTY)
    p, _, _ = nacti_soubor(_TEST_VLASTNI, "vlastni.csv")
    pr = sestav_pravidla(p, obj)
    ocekavej(len(pr) == 2 and pr[0].akce == "allow" and pr[1].akce == "deny", "akce accept/drop")
    ocekavej(text_site(pr[0].cil) == "10.8.8.8 10.9.9.0/30", f"vnořená skupina ({text_site(pr[0].cil)})")
    ocekavej(pr[0].port_text == ["22", "443"], f"dva porty ({pr[0].port_text})")
    ocekavej(not pr[0].nerozbalene, "cyklus ve skupině nevadí")
    vystup, _ = porovnej([{"name": "x", "src": "10.39.255.2", "dst": "10.9.9.1", "proto": "tcp",
                           "port": "443", "expected": "allow"}], pr)
    ocekavej(vystup[0]["verdikt"] == V_OK, "shoda přes objekt")

    vzory = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vzory-fw")
    if os.path.isdir(vzory):
        print("konfigurace firewallů (vzory-fw/)")
        p, _, _ = nacti_cestu(vzory)
        pr = sestav_pravidla(p, Objekty())
        podle = {}
        for x in pr:
            podle.setdefault(x.firewall, []).append(x)
        ocekavej(sorted(podle) == ["FW-L48-01", "PA-L35-01", "R-L52-01"], f"tři firewally ({sorted(podle)})")
        forti = {x.nazev: x for x in podle.get("FW-L48-01", [])}
        ocekavej(text_site(forti["7 sprava-na-servery"].cil) == "10.48.1.1 10.48.20.10/31 10.48.20.12/31",
                 "Fortinet: skupina s rozsahem")
        ocekavej(forti["7 sprava-na-servery"].port_text == ["tcp/22", "tcp/443"], "Fortinet: skupina služeb")
        ocekavej(not forti["12 vypnuto"].aktivni and forti["15"].akce == "deny", "Fortinet: status a výchozí deny")
        ocekavej(forti["9 aktualizace"].nerozbalene == {"UPDATE-WEB"}, "Fortinet: FQDN zůstane jménem")
        pa = {x.nazev: x for x in podle.get("PA-L35-01", [])}
        ocekavej(text_site(pa["dns"].cil) == "10.35.0.53", "Palo Alto: sdílený objekt")
        ocekavej(pa["sprava"].port_text == ["tcp/22", "tcp/443"], "Palo Alto: service-group + service-https")
        ocekavej(not pa["telnet-zakaz"].aktivni, "Palo Alto: disabled")
        ci = {(x.politika, x.nazev): x for x in podle.get("R-L52-01", [])}
        ocekavej(text_site(ci[("IN-L52", "10")].zdroj) == "10.39.255.1 10.39.254.0/24", "Cisco: object-group")
        ocekavej(ci[("IN-L52", "20")].port_text == ["udp/123"], "Cisco: jméno portu ntp")
        ocekavej(text_site(ci[("IN-L52", "40")].zdroj) == "10.52.0.0/16", "Cisco: wildcard maska")
        ocekavej(not ci[("NEPOUZITY", "10")].aktivni, "Cisco: ACL mimo rozhraní je neaktivní")
        ocekavej(not ci[("10", "8")].aktivni, "Cisco: access-class na vty se nepočítá")

    print("\n" + ("VŠE V POŘÁDKU" if not chyby else f"CHYB: {len(chyby)}"))
    return 1 if chyby else 0


# ───────────────────────────── NetBox Script ─────────────────────────────

try:
    from extras.scripts import Script, FileVar, StringVar, ChoiceVar, BooleanVar
except ImportError:  # spuštěno mimo NetBox
    Script = None

if Script is not None:
    name = "Matice z firewallů"

    def _precti_upload(soubor):
        if not soubor:
            return None
        obsah = soubor.read()
        return obsah.decode("utf-8-sig") if isinstance(obsah, bytes) else obsah

    def _ipf_z_pluginu(log):
        """Připojení k IP Fabricu podle zdroje v pluginu ipfabric_netbox, jinak z prostředí."""
        try:
            from ipfabric_netbox.models import IPFabricSource
            zdroj = IPFabricSource.objects.order_by("pk").first()
        except Exception:
            zdroj = None
        if zdroj is not None and zdroj.url:
            par = zdroj.parameters or {}
            auth = par.get("auth") or par.get("token")
            verify = par.get("verify", True)
            if isinstance(auth, (list, tuple)) and len(auth) == 2 and all(auth):
                log(f"IP Fabric ze zdroje pluginu „{zdroj.name}“ (jméno a heslo)")
                return IPFabric(zdroj.url, user=auth[0], password=auth[1], verify=verify)
            if isinstance(auth, str) and auth:
                log(f"IP Fabric ze zdroje pluginu „{zdroj.name}“ (API token)")
                return IPFabric(zdroj.url, token=auth, verify=verify)
        url, user, heslo = (os.environ.get(k) for k in ("IPF_URL", "IPF_USER", "IPF_PASS"))
        token = os.environ.get("IPF_TOKEN")
        if url and (token or (user and heslo)):
            log("IP Fabric z proměnných prostředí IPF_URL/…")
            return IPFabric(url, token=token, user=user, password=heslo,
                            verify=_overeni(os.environ.get("IPF_VERIFY"), os.environ.get("IPF_CA"),
                                            CA_KONTEJNER))
        raise RuntimeError("Není zdroj IP Fabricu v pluginu ani IPF_URL v prostředí.")

    class _Spolecne:
        def _nacti(self, data):
            objekty = Objekty()
            text_obj = _precti_upload(data.get("objekty"))
            if text_obj:
                objekty.nacti_csv(text_obj)
            radky, nat_radky = [], []
            soubor = data.get("pravidla")
            if soubor:
                obsah = soubor.read()
                if isinstance(obsah, str):
                    obsah = obsah.encode("utf-8")
                p, n, o = nacti_bajty(obsah, getattr(soubor, "name", "upload"))
                objekty.nacti_ipf(o)
                radky += p
                nat_radky += n
                self.log_info(f"Nahraný soubor: {len(p)} pravidel, {len(n)} NAT")
            if data.get("z_ipf"):
                ipf = _ipf_z_pluginu(self.log_info)
                snapshot = (data.get("snapshot") or "$last").strip()
                stazeno = stahni_z_ipf(ipf, snapshot, self.log_info)
                p, n, o = nacti_soubor(json.dumps(stazeno), "ipf")
                radky += p
                nat_radky += n
            if not radky:
                raise RuntimeError("Nahrajte soubor s pravidly, nebo zaškrtněte stažení z IP Fabricu.")
            pravidla = sestav_pravidla(radky, objekty)
            souhrn_pravidel(pravidla, self.log_info)
            return pravidla, sestav_nat(nat_radky)

    class MaticeZFirewallu(_Spolecne, Script):
        class Meta:
            name = "Matice z firewallů"
            description = ("Pravidla firewallů (soubor nebo IP Fabric) převede na komunikační matici "
                           "s rozbalenými objekty. Výstup je CSV ke stažení.")
            commit_default = False
            scheduling_enabled = False

        pravidla = FileVar(required=False, label="Pravidla",
                           description="konfigurace Fortinet/Palo Alto/Cisco, ZIP s více konfiguracemi, JSON/CSV z IP Fabricu nebo CSV podle fw-pravidla-vzor.csv")
        objekty = FileVar(required=False, label="Objekty",
                          description="CSV jmeno,hodnota (jen pro vlastní CSV se jmény objektů)")
        z_ipf = BooleanVar(required=False, default=False, label="Stáhnout z IP Fabricu")
        snapshot = StringVar(required=False, default="$last", label="Snímek IP Fabricu")
        format_vystupu = ChoiceVar(choices=(("matice", "Matice z firewallů"),
                                            ("rozbalena", "Matice, řádek pro každou dvojici zdroj × cíl"),
                                            ("simulace", "Jen konkrétní pravidla ve formátu pro kontrolu matice")),
                                   default="matice", label="Výstup")

        def run(self, data, commit):
            try:
                pravidla, _ = self._nacti(data)
            except Exception as e:
                self.log_failure(str(e))
                return f"Neprovedeno: {e}"
            vystup = io.StringIO()
            if data.get("format_vystupu") == "simulace":
                radky = matice_pro_simulaci(pravidla)
                sloupce = ["name", "src", "dst", "proto", "port", "expected"]
            else:
                radky = matice_z_pravidel(pravidla, rozbalit=data.get("format_vystupu") == "rozbalena")
                sloupce = SLOUPCE_MATICE_FW
            w = csv.DictWriter(vystup, fieldnames=sloupce, extrasaction="ignore")
            w.writeheader()
            w.writerows(radky)
            self.log_success(f"Řádků výstupu: {len(radky)}")
            return vystup.getvalue()

    class PorovnaniMaticeSFirewally(_Spolecne, Script):
        class Meta:
            name = "Porovnání matice s pravidly firewallů"
            description = ("Ke každému řádku matice najde pravidla firewallů, která ho povolují "
                           "nebo zakazují, a vypíše konkrétní povolení, která v matici chybí.")
            commit_default = False
            scheduling_enabled = False

        matice = FileVar(label="Matice", description="CSV name,src,dst,proto,port,expected")
        pravidla = FileVar(required=False, label="Pravidla",
                           description="konfigurace Fortinet/Palo Alto/Cisco, ZIP s více konfiguracemi, JSON/CSV z IP Fabricu nebo CSV podle fw-pravidla-vzor.csv")
        objekty = FileVar(required=False, label="Objekty", description="CSV jmeno,hodnota")
        z_ipf = BooleanVar(required=False, default=False, label="Stáhnout z IP Fabricu")
        snapshot = StringVar(required=False, default="$last", label="Snímek IP Fabricu")

        def run(self, data, commit):
            try:
                pravidla, nat = self._nacti(data)
                matice = list(csv.DictReader(io.StringIO(_precti_upload(data["matice"]))))
            except Exception as e:
                self.log_failure(str(e))
                return f"Neprovedeno: {e}"
            vystup, navic = porovnej(matice, pravidla, nat)
            pocty = {}
            for r in vystup:
                pocty[r["verdikt"]] = pocty.get(r["verdikt"], 0) + 1
                zprava = f"{r['name']}: {r['verdikt']}"
                if r["verdikt"] == V_OK:
                    self.log_success(zprava)
                elif r["verdikt"] in (V_PORUSENI, V_ZAKAZANO, V_BEZ, V_CHYBA):
                    self.log_failure(zprava)
                else:
                    self.log_warning(zprava)
            self.log_info("──────── SOUHRN ────────")
            for v, n in sorted(pocty.items(), key=lambda x: -x[1]):
                self.log_info(f"{v}: {n}× ({VYSVETLENI[v]})")
            self.log_info(f"Konkrétních povolení, která matice nepokrývá: {len(navic)}")
            out = io.StringIO()
            w = csv.DictWriter(out, fieldnames=["name", "src", "dst", "proto", "port", "expected",
                                                "verdikt", "povoluje", "zakazuje", "poznamka"])
            w.writeheader()
            w.writerows(vystup)
            out.write("\n# Konkrétní povolení, která matice nepokrývá\n")
            w2 = csv.DictWriter(out, fieldnames=SLOUPCE_MATICE_FW, extrasaction="ignore")
            w2.writeheader()
            w2.writerows(matice_z_pravidel(navic))
            return out.getvalue()

    script_order = (MaticeZFirewallu, PorovnaniMaticeSFirewally)


if __name__ == "__main__":
    sys.exit(hlavni())
