# commatrix: skripty kontroly komunikační matice

Na RHEL9 je tento adresář v `/opt/netbox-offline/commatrix` a dostupný i jako `/opt/commatrix`
(stejná cesta jako na původním stroji). Všechny skripty používají jen standardní knihovnu Pythonu,
takže na hostiteli stačí systémový `python3` z RHEL9 bez doinstalovaných balíčků.

## Matice

Formát (hlavička povinná):

```
name,src,dst,proto,port,expected
Sprava - SSH na pristupovy switch L35,10.39.255.1,10.35.255.194,tcp,22,allow
Sprava - telnet na L35 je zakazan,10.39.255.1,10.35.255.194,tcp,23,deny
```

| Soubor | Pro |
|---|---|
| `matice-demo.csv` | první demo snímek `8dc4dd8b-afc0-46ae-995c-38800e1df781` (36 řádků) |
| `matice-demo2.csv` | druhý demo snímek `22443e66-2430-4a55-b953-d7601b3f5148` (40 řádků). Opakovaná kontrola po záměně slabých zdrojů neověřena, viz [CLAUDE.md](../CLAUDE.md) |
| `matice-z-firewallu.csv` | kandidátní matice odvozená z pravidel firewallů (výstup `fw_na_matici.py`) |
| `fw-pravidla-vzor.csv`, `fw-objekty-vzor.csv` | vzor vlastního formátu pravidel a objektů pro `fw_matice.py` |
| `vzory-fw/` | malé ukázkové konfigurace Fortinet, Palo Alto a Cisco (testy `fw_matice.py test`) |
| `matrix-vzor.csv` | vzor formátu |
| `doklady/ipfabric-dashboard-22443e66.pdf` | dashboard IP Fabricu ke snímku 22443e66 (referenční počty pro kontrolu importu) |

Matice je vázaná na snímek: adresy v ní musí v kontrolovaném snímku existovat.

Výsledek kontroly má čtyři verdikty: **OK**, **PORUŠENÍ MATICE** (zakázané prochází, řeší bezpečnost),
**CHYBÍ PRAVIDLO** (povolené zahodí firewall, řeší správce pravidel), **NEDOSTUPNÉ** (zahozeno bez
firewallu, chybí trasa, řeší síťaři). Běh s nálezy končí v NetBoxu stavem „failed“, to je záměr.

## NetBox skripty (Customization → Scripts)

Nahrává a registruje je `deploy/install-commatrix.sh` (spustit po každé změně).

| Soubor | Skript |
|---|---|
| `commatrix_v2.py` | **Kontrola komunikační matice — v2**: verdikty s odkazy na zařízení, souhrn podle závažnosti, CSV výstup. Pole `cesta` = soubor v kontejneru, např. `/opt/netbox/netbox/scripts/matice-demo2.csv` |
| `commatrix_script.py` | první verze kontroly (bez odkazů na zařízení) |
| `fw_prehled_script.py` | **Přehled firewallových pravidel**: široká povolení k revizi, přehled po prvcích. Celý běh z nástěnky zatím neověřen |
| `fw_matice.py` | **Matice z firewallů** a **Porovnání matice s pravidly firewallů**, viz [Matice z firewallů](#matice-z-firewallů) |

Čtou `IPF_URL`, `IPF_USER`, `IPF_PASS`, `IPF_SNAPSHOT` z `/opt/netbox-offline/env/netbox.env`.

## Skripty pro NetBox shell

Spouští se přes `deploy/nb-shell.sh` (náhrada `docker compose exec -T netbox manage.py shell < …`).

| Soubor | Co dělá |
|---|---|
| `push_ipf_data.py` | stáhne 11 tabulek snímku z IP Fabric API a vloží je do pluginu (zdroj v režimu *remote*); pak se spustí ingesce |
| `primarni_ip.py` | nastaví zařízením primární IP |
| `prefixy.py` | založí prefixy z naimportovaných adres |
| `export_konfigurace.py` | export konfigurace, která je jen v databázi (mapy, skripty, nástěnky, revize) do JSON (adresář `export-konfigurace/` v kořeni repa), viz [Záloha do gitu](#záloha-do-gitu) |

```bash
# import snímku z IP Fabricu
/opt/netbox-offline/deploy/nb-shell.sh /opt/commatrix/push_ipf_data.py IPF_SNAPSHOT=22443e66-2430-4a55-b953-d7601b3f5148
# spuštění ingesce (merge dělá plugin sám, sync má auto_merge)
podman exec -i netbox /opt/netbox/netbox/manage.py shell <<'PY'
from ipfabric_netbox.models import IPFabricSync
from users.models import User
s = IPFabricSync.objects.first()
u = User.objects.filter(is_superuser=True).order_by('pk').first()
print('job:', s.enqueue_sync_job(adhoc=True, user=u))
PY
```

Pořadí je vždy **push → ingesce → merge**. Přepnutí snímku nevyčistí objekty ze starého snímku,
úklid je v `docs/provoz-netboxu-s-ipfabric.html`, kapitola 7.

### Snímek bez připojení k IP Fabricu

Na stroji, který na IP Fabric vidí (třeba starý Ubuntu stroj), uložit snímek do JSON:

```bash
cd /opt/netbox-docker && docker compose exec -T \
  -e IPF_SNAPSHOT=22443e66-2430-4a55-b953-d7601b3f5148 \
  -e IPF_DUMP_DIR=/opt/netbox/netbox/scripts/snapshot-22443e66 \
  netbox /opt/netbox/netbox/manage.py shell < /opt/commatrix/push_ipf_data.py
docker compose cp netbox:/opt/netbox/netbox/scripts/snapshot-22443e66 ./snapshot-22443e66
```

Přenést adresář na RHEL9 a nahrát:

```bash
podman cp snapshot-22443e66 netbox:/opt/netbox/netbox/scripts/
podman exec -u root netbox chown -R netbox:root /opt/netbox/netbox/scripts/snapshot-22443e66
/opt/netbox-offline/deploy/nb-shell.sh /opt/commatrix/push_ipf_data.py IPF_LOAD_DIR=/opt/netbox/netbox/scripts/snapshot-22443e66
```

Ve výpisu má být `Ctu ulozeny snapshot z …`. Pozor: kontrola matice (simulace cest) ale potřebuje
živý IP Fabric; offline jde jen inventář.

## Nástroje pro hostitele

Čtou `/opt/commatrix/ipf.env` (vzor `ipf.env.example`, práva 600).

| Soubor | Co dělá |
|---|---|
| `commatrix_check.py` | kontrola matice bez NetBoxu, výstup CSV (`python3 commatrix_check.py matice.csv --out report.csv`) |
| `ipf_discover.py` | zmapuje tabulky a sloupce, které instance IP Fabricu nabízí |
| `ipf_to_netbox.py` | starší import přes REST API NetBoxu (nahrazen pluginem + `push_ipf_data.py`) |
| `fw_discover.py` | zjistí dostupné tabulky bezpečnostních pravidel |
| `fw_na_matici.py` | převede pravidla firewallů na kandidátní matici `matice-z-firewallu.csv` (obrácená kontrola) |
| `fw_prehled.py` | přehled kvality pravidel do CSV |
| `fw_matice.py` | matice z pravidel firewallů a porovnání s maticí, viz níže |

`provoz-netbox-ipfabric.txt` je textová verze provozní dokumentace.

## Matice z firewallů

`fw_matice.py` sestaví komunikační matici z pravidel firewallů a porovná ji s naší maticí
(`name,src,dst,proto,port,expected`). Běží jen na NetBox serveru: z příkazové řádky systémovým
`python3` (jen standardní knihovna) nebo v NetBoxu jako dva NetBox Scripty. Nahrazuje
`fw_na_matici.py`, který bral jen první adresu z pravidla a pravidla se zdrojem any zahazoval
(z 1732 pravidel demo snímku zbylo 6).

**Odkud se berou pravidla** (`--pravidla`, lze opakovat; soubor, ZIP nebo celý adresář):

| Zdroj | Jak ho poznat | Poznámka |
|---|---|---|
| Fortinet FortiGate | `show full-configuration` nebo záloha konfigurace (`config firewall policy`) | adresy, rozsahy, skupiny adres, služby a skupiny služeb, VDOMy; výchozí akce deny; FQDN, geo a Internet Service zůstanou jménem |
| Palo Alto PAN-OS / Panorama | XML export running-config | `shared` + vsys, device-group pre/post rulebase; `application-default` se nerozbalí (port podle aplikace), aplikace jsou ve sloupci `popis` |
| Cisco IOS / IOS-XE / NX-OS | `show running-config` | ACL pojmenované i číslované, object-group network, wildcard masky, jména portů (`www`, `ntp`…). ACL, které nejsou na rozhraní (`ip access-group`), se berou jako neaktivní; `access-class` na vty jen jako přístup na prvek |
| IP Fabric API | `--ipf` (čte `ipf.env`, umí `IPF_TOKEN` i jméno a heslo, CA z instalace) | tabulky `security/acl`, `security/zone-firewall/policies`, `security/nat44`; `--uloz-json` uloží data pro práci offline |
| IP Fabric, uložená data | JSON z `--uloz-json` nebo z `push_ipf_data.py`, CSV export tabulky z UI | |
| vlastní CSV | `fw-pravidla-vzor.csv` (+ objekty `fw-objekty-vzor.csv` přes `--objekty`) | pro výrobce, na kterého čtečka není; oddělovač `,` `;` i tabulátor |

Typ souboru se pozná podle obsahu, přípona nerozhoduje. Objekty se rozbalují v rámci jednoho souboru
(stejná jména na různých firewallech se nepletou). Co rozbalit nejde, je ve sloupci `nerozbalene_objekty`
a skript to vypíše.

```bash
cd /opt/commatrix
python3 fw_matice.py test                                   # vestavěné kontroly, nic nepotřebuje

# 1) matice z firewallů: všechny konfigurace v adresáři (nebo ZIP)
python3 fw_matice.py matice --pravidla /cesta/konfigurace-fw/ --out fw-matice.csv
#    --rozbalit       řádek pro každou dvojici zdroj × cíl (do 200 kombinací na pravidlo)
#    --pro-simulaci matice-z-fw.csv   konkrétní pravidla ve formátu matice pro commatrix_check.py

# 2) totéž z IP Fabricu, zároveň uložit data, ať jde příště pracovat offline
python3 fw_matice.py matice --ipf --snapshot <id> --uloz-json pravidla-<id>.json --out fw-matice.csv

# 3) porovnání naší matice s pravidly
python3 fw_matice.py porovnej --matice matice-demo2.csv --pravidla /cesta/konfigurace-fw/ \
    --out porovnani.csv --navic pravidla-navic.csv
```

**Sloupce matice z firewallů:** firewall, lokalita (VDOM/vsys/device-group), politika (zóny nebo rozhraní
`odkud -> kam`, u Cisco jméno ACL), pravidlo, poradi, akce (allow/deny), zdroj, cil (sítě, `any`), protokol,
port (`tcp/22`, `udp/53`, `any`), typ (`konkretni` / `siroke (zdroj any)` …), nerozbalene_objekty, popis
(negace, aplikace, kde je ACL použitá), zdroj_dat.

**Verdikty porovnání** (každý řádek naší matice proti všem firewallům; na každém firewallu a politice
rozhoduje první shodné pravidlo v pořadí):

| Verdikt | Význam |
|---|---|
| OK | povolené má konkrétní povolující pravidlo, zakázané nic nepovoluje |
| POVOLENO JEN SIROKYM PRAVIDLEM | projde jen díky pravidlu se zdrojem nebo cílem any; konkrétní pravidlo chybí |
| ZAKAZANO PRAVIDLEM | matice povoluje, firewall zakazuje (konkrétně, nebo jen úklidovým deny any) |
| BEZ PRAVIDLA | matice povoluje, žádné pravidlo se neshoduje |
| POVOLENO, MA BYT ZAKAZANO | matice zakazuje, firewall povoluje |
| FIREWALLY SE NESHODUJI | jeden firewall povoluje, jiný konkrétně zakazuje; rozhodne cesta |
| CHYBA RADKU MATICE | řádek nejde přečíst |

`--navic` vypíše konkrétní povolující pravidla, na která nepadl žádný řádek matice: kandidáti, co
v matici chybí (nebo zbytečná pravidla). Cílový NAT (DNAT) z IP Fabricu se zohlední: řádek mířící na
veřejnou adresu se ověří i proti přeložené adrese.

**Omezení:** bez simulace cesty skript neví, přes který firewall provoz skutečně jde, a zóny
a rozhraní neověřuje (jen je ukazuje). Výsledek je proto „co říkají pravidla“, ne „co projde“; skutečnou
cestu ověřuje `commatrix_check.py` / `commatrix_v2.py` simulací v IP Fabricu. Uživatelé, aplikace
(App-ID), plány a negace se nevyhodnocují, negace je v `popis`. Jen IPv4.

**V NetBoxu** (Customization → Scripts, registruje `deploy/install-commatrix.sh`):
*Matice z firewallů* (nahrát konfiguraci nebo ZIP s více konfiguracemi, případně zaškrtnout stažení
z IP Fabricu; výstup CSV ke stažení) a *Porovnání matice s pravidly firewallů* (navíc nahrát matici).
IP Fabric bere ze zdroje pluginu ipfabric_netbox (token nebo jméno a heslo), jinak z `IPF_URL`/… v prostředí.

Výstupy obsahují adresy a pravidla firewallů, do gitu nepatří (`.gitignore`).

## Záloha do gitu

`zaloha_na_git.sh` (Romanův skript pro původní Ubuntu stroj) zkopíruje skripty a data z `/opt/commatrix`
(`*.py *.csv *.txt *.md *.sh`, nikdy `ipf.env` ani `dump/`), vybrané soubory z `/opt/netbox-docker`
(bez `env/`) do `reference/puvodni-netbox-docker/`, spustí `export_konfigurace.py` a vyzvedne JSONy do
`export-konfigurace/`. Commituje do větve `zaloha-<datum>` (main je chráněný) a vypíše odkaz na pull request. Před commitem
zkontroluje, že se nepřidává tajný soubor ani hodnota hesla z `ipf.env` nebo heslo zapsané v kódu
(výjimky do `.zaloha-povoleno`). Volby `--bez-push`, `--bez-exportu`, `--zprava "text"`. Podrobně
v [docs/ZALOHA-NA-GIT.md](../docs/ZALOHA-NA-GIT.md) (kap. 11). Doklady (`doklady/*.pdf`) se zálohují taky.

`export_konfigurace.py` exportuje konfiguraci, která je jen v databázi: transformační mapy pluginu,
registrace NetBox Scriptů, nástěnky a aktivní konfigurační revizi. Záměrně vynechává `IPFabricSource`
(přístupové údaje), provozní data pluginu a klíče revize s PASSWORD/SECRET/TOKEN/KEY/CREDENTIAL.
Na RHEL9: `deploy/nb-shell.sh /opt/commatrix/export_konfigurace.py`.
