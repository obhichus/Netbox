# Přihlašování do NetBoxu přes Active Directory (LDAP)

**Krátce:** přeinstalace není potřeba a na RHEL 9.6 se nic doinstalovat nemusí. Obraz NetBoxu
v offline balíčku (netbox-docker `v4.6.10-5.0.2`) už obsahuje `python-ldap` 3.4.7 a
`django-auth-ldap` 5.3.0. AD se zapíná jen konfigurací: proměnné v `env/netbox.env`, certifikát CA
a jeden konfigurační soubor `configuration/ldap_extra.py`. Data ani databáze se nemění.

Lokální účty NetBoxu (např. `admin`) fungují i po zapnutí AD. Když AD nebo síť k řadičům selže,
přihlásíte se lokálním superuživatelem. Ten účet proto nerušte.

Ověřeno 2026-12-10 na obrazu `netboxcommunity/netbox:v4.6.10-5.0.2` proti testovacímu LDAP serveru
s LDAPS a vlastní CA: přihlášení členů skupin, vnořená skupina, superuživatel ze skupiny, odmítnutí
uživatele bez skupiny a špatného hesla, práva z mapované skupiny (čtení `dcim`/`ipam` ano, zápis ne),
odmítnutí serveru s certifikátem od neznámé CA, lokální `admin` dál funguje. Se skutečným AD SŽ
ověřeno není.

## 1. Co je potřeba od správce AD

Tento seznam lze poslat správci AD tak, jak je.

1. **Servisní účet pro čtení** (bind účet), např. `svc-netbox-ldap`:
   - běžný doménový uživatel bez dalších práv, jen čtení adresáře (výchozí právo „Authenticated Users“ stačí),
   - heslo bez vypršení (nebo domluvit postup při změně hesla), nesmí se s ním přihlašovat interaktivně,
   - potřebujeme jeho **celé DN** (např. `CN=svc-netbox-ldap,OU=Servisni ucty,DC=firma,DC=local`) a heslo
     (předat bezpečně, ne e-mailem).
2. **Řadiče domény pro LDAPS:** DNS jména (ne IP, kvůli certifikátu) alespoň dvou řadičů, port **636**
   (LDAPS). Alternativa: Global Catalog 3269, nebo 389 se StartTLS. Nešifrovaný LDAP 389 nepoužijeme,
   šlo by po síti heslo uživatele.
3. **Certifikát CA**, která vydala certifikáty řadičů (kořenová a případně mezilehlá CA), ve formátu
   PEM (Base-64, `.crt`/`.cer`). Certifikát řadiče musí mít v SAN jméno, přes které se připojujeme.
4. **Base DN uživatelů:** OU, pod kterou jsou účty lidí, kteří se budou přihlašovat
   (např. `OU=Uzivatele,DC=firma,DC=local`, klidně i celá doména `DC=firma,DC=local`).
5. **Base DN skupin:** OU se skupinami pro NetBox (např. `OU=Skupiny,DC=firma,DC=local`).
6. **Skupiny pro NetBox** (bezpečnostní skupiny, smí být vnořené) a jejich celá DN. Navrhujeme tři:
   - `NetBox-Ctenari` – jen čtení,
   - `NetBox-Editori` – úpravy dat (zařízení, IP adresy, import),
   - `NetBox-Admini` – superuživatel NetBoxu (všechna práva včetně správy uživatelů).
   Názvy mohou být jiné, podle zvyklostí SŽ. Přihlásit se smí jen člen některé z nich.
7. **Atributy:** přihlašovací jméno `sAMAccountName` (uživatel píše `jnovak`, ne `jnovak@firma.local`
   ani `FIRMA\jnovak`), dále `givenName`, `sn`, `mail`. Pokud SŽ používá jiné, sdělit které.
8. **Firewall:** povolit TCP **636** (případně 3269) z **IP adresy NetBox serveru** na uvedené řadiče
   domény. Opačný směr není potřeba.

Od nás správce AD potřebuje jen IP adresu NetBox serveru (kvůli firewallu).

## 2. Jak se z AD stanou práva v NetBoxu

- Při prvním přihlášení NetBox účet sám založí (jméno, příjmení, e-mail z AD) a při každém dalším ho
  aktualizuje. Hesla AD se v NetBoxu neukládají.
- `AUTH_LDAP_REQUIRE_GROUP_DN`: kdo není v žádné z uvedených skupin, nepřihlásí se.
- `AUTH_LDAP_IS_SUPERUSER_DN`: členové jsou superuživatelé (všechna práva).
- `AUTH_LDAP_MIRROR_GROUPS=true`: NetBox vytvoří skupiny se stejným názvem (`cn`) jako v AD a při
  přihlášení do nich uživatele zařadí. **Práva se nastavují v NetBoxu** (Admin → Oprávnění,
  Object Permissions) těmto skupinám, např.:
  - `NetBox-Ctenari`: akce *view*, typy objektů všechny (nebo jen DCIM, IPAM),
  - `NetBox-Editori`: akce *view, add, change, delete* nad DCIM, IPAM a pluginem IP Fabric, plus
    *run* nad Scripty (kontrola matice).
- Vnořené skupiny AD se vyhodnocují (`NestedActiveDirectoryGroupType`), uživatel tedy může být
  ve skupině `NetBox-Editori` přes další skupinu.

## 3. Postup na serveru, kde NetBox už běží

Vše jako root na NetBox serveru. Instalace je v `/opt/netbox-offline`.

### 3.1 Ověřit, že obraz knihovny má

```bash
podman exec netbox /opt/netbox/venv/bin/python -c "import ldap, django_auth_ldap; print(ldap.__version__, django_auth_ldap.__version__)"
# ocekavano: 3.4.7 5.3.0
```

### 3.2 Nahrát dva soubory z repa

Z repa (větev `main`, po sloučení tohoto PR) přenést na server:

- `configuration/ldap_extra.py` → `/opt/netbox-offline/configuration/ldap_extra.py`
- `deploy/ldap-test.sh` → `/opt/netbox-offline/deploy/ldap-test.sh` (`chmod 755`)

a do obou quadletů přidat řádek s připojením souboru (za řádek s `plugins.py`):

```bash
for q in /etc/containers/systemd/netbox.container /etc/containers/systemd/netbox-worker.container; do
  grep -q ldap_extra.py "$q" || sed -i '/configuration\/plugins.py/a Volume=/opt/netbox-offline/configuration/ldap_extra.py:/etc/netbox/config/ldap/extra.py:ro,z' "$q"
done
chmod 644 /opt/netbox-offline/configuration/ldap_extra.py
systemctl daemon-reload
```

Nová instalace z balíčku (po tomto PR) to má hotové, `deploy/install.sh` soubor i řádky v quadletech
nainstaluje sám.

### 3.3 Certifikát CA od AD

Certifikát CA (soubor od správce AD, např. `sz-root-ca.crt`) přidat do systémových certifikátů RHEL
a znovu sestavit soubor, který vidí kontejnery:

```bash
cp sz-root-ca.crt /etc/pki/ca-trust/source/anchors/
update-ca-trust
cat /etc/pki/tls/certs/ca-bundle.crt /opt/netbox-offline/env/ipfabric-ca.crt 2>/dev/null \
  > /opt/netbox-offline/env/ca-bundle.crt
chmod 644 /opt/netbox-offline/env/ca-bundle.crt
```

Přes systémové certifikáty proto, že `deploy/configure-ipfabric.py` soubor `env/ca-bundle.crt` při každém
běhu skládá znovu ze systémových certifikátů a CA IP Fabricu. Certifikát AD jen připsaný na konec
`ca-bundle.crt` by tím zmizel.

### 3.4 Konfigurace v `env/netbox.env`

V `/opt/netbox-offline/env/netbox.env` je na konci zakomentovaný blok `Prihlasovani pres Active
Directory` (u starší instalace ho zkopírujte z `env/netbox.env.example`). Odkomentovat a doplnit
hodnotami od správce AD:

```ini
REMOTE_AUTH_BACKEND=netbox.authentication.LDAPBackend
AUTH_LDAP_SERVER_URI=ldaps://dc01.firma.local:636 ldaps://dc02.firma.local:636
AUTH_LDAP_BIND_DN=CN=svc-netbox-ldap,OU=Servisni ucty,DC=firma,DC=local
AUTH_LDAP_BIND_PASSWORD=heslo-servisniho-uctu
LDAP_CA_CERT_FILE=/etc/netbox-ca/ca-bundle.crt
LDAP_IGNORE_CERT_ERRORS=false
AUTH_LDAP_USER_SEARCH_BASEDN=OU=Uzivatele,DC=firma,DC=local
AUTH_LDAP_USER_SEARCH_ATTR=sAMAccountName
AUTH_LDAP_GROUP_SEARCH_BASEDN=OU=Skupiny,DC=firma,DC=local
AUTH_LDAP_GROUP_SEARCH_CLASS=group
AUTH_LDAP_REQUIRE_GROUP_DN=CN=NetBox-Ctenari,OU=Skupiny,DC=firma,DC=local;CN=NetBox-Editori,OU=Skupiny,DC=firma,DC=local;CN=NetBox-Admini,OU=Skupiny,DC=firma,DC=local
AUTH_LDAP_IS_SUPERUSER_DN=CN=NetBox-Admini,OU=Skupiny,DC=firma,DC=local
AUTH_LDAP_MIRROR_GROUPS=true
AUTH_LDAP_FIND_GROUP_PERMS=true
```

Pozor:

- **`REMOTE_AUTH_ENABLED` nechat `false`** (nebo vůbec neuvádět). To je přihlášení podle HTTP hlavičky
  z reverzní proxy (SSO), s LDAP nesouvisí. Se zapnutým by se dalo přihlásit podvrženou hlavičkou
  `Remote-User`. Pro LDAP stačí `REMOTE_AUTH_BACKEND`.
- Víc skupin v `AUTH_LDAP_REQUIRE_GROUP_DN` a `AUTH_LDAP_IS_SUPERUSER_DN` se odděluje **středníkem**
  (DN obsahují čárky). Umí to `configuration/ldap_extra.py`, samotný obraz bere jen jednu skupinu.
- Víc řadičů v `AUTH_LDAP_SERVER_URI` se odděluje mezerou, použije se první dostupný.
- `AUTH_LDAP_IS_ADMIN_DN` z návodů k netbox-docker nepoužívejte, NetBox 4.x příznak `is_staff` nemá.
- Heslo servisního účtu se do `netbox.env` píše tak, jak je, bez uvozovek. `netbox.env` má práva 600
  a do gitu nepatří.

### 3.5 Restart a test

```bash
systemctl restart netbox netbox-worker
/opt/netbox-offline/deploy/ldap-test.sh            # spojeni, TLS, servisni ucet
/opt/netbox-offline/deploy/ldap-test.sh jnovak     # + uzivatel, jeho skupiny, smi se prihlasit / superuzivatel
```

`ldap-test.sh` použije přesně tu konfiguraci, kterou má běžící kontejner, nic v databázi nemění
a heslo uživatele nezkouší. Obraz neobsahuje `ldapsearch`, test proto používá `openssl s_client`
(TLS a certifikát) a stejný kód `django-auth-ldap`, kterým se NetBox přihlašuje. Výstup v pořádku:

```
=== 2. TLS spojeni na servery z AUTH_LDAP_SERVER_URI (overeni certifikatu proti LDAP_CA_CERT_FILE)
dc01.firma.local:636 OK, certifikat overen (subject=CN=dc01.firma.local)
=== 3. servisni ucet, uzivatel a skupiny (stejny kod jako pri prihlaseni)
bind servisniho uctu OK
uzivatel: CN=Jan Novak,OU=Uzivatele,DC=firma,DC=local
  skupiny pod OU=Skupiny,DC=firma,DC=local (2): NetBox-Editori, Sitovy tym
  smi se prihlasit (AUTH_LDAP_REQUIRE_GROUP_DN): ANO
  superuzivatel (AUTH_LDAP_IS_SUPERUSER_DN): NE
```

Pak se přihlásit do webu účtem z AD (`jnovak` a heslo do domény) a v Admin → Oprávnění nastavit
práva skupinám (kap. 2). Skupiny se v NetBoxu objeví po prvním přihlášení jejich člena, nebo je lze
založit ručně se stejným názvem.

Podrobný průběh přihlášení: `AUTH_LDAP_DEBUG=true` v `netbox.env`, restart, a `podman logs -f netbox`
(po vyřešení zase vypnout).

### 3.6 Vypnutí

Zakomentovat `REMOTE_AUTH_BACKEND` v `netbox.env` a `systemctl restart netbox netbox-worker`.
Účty založené z AD zůstanou, přihlásit se jimi ale nepůjde (nemají lokální heslo).

## 4. Časté chyby

| Příznak (`ldap-test.sh` / log) | Příčina | Řešení |
|---|---|---|
| `certificate verify failed (self-signed certificate in certificate chain)` | CA od AD chybí v `env/ca-bundle.crt` | kap. 3.3, pak restart |
| `hostname mismatch` / `Verify return code: 62` | v `AUTH_LDAP_SERVER_URI` je IP nebo jiné jméno, než má certifikát řadiče | použít DNS jméno z certifikátu |
| `Connection refused`, `timed out`, `Can't contact LDAP server` | firewall nebo DNS | povolit TCP 636 ze serveru NetBox; `getent hosts dc01.firma.local` |
| `spatne jmeno nebo heslo servisniho uctu` | `AUTH_LDAP_BIND_DN` musí být celé DN, ne `FIRMA\svc` | DN od správce AD |
| `uzivatel ... nenalezen` | uživatel není pod `AUTH_LDAP_USER_SEARCH_BASEDN` nebo jiný atribut než `sAMAccountName` | rozšířit base DN (třeba na celou doménu) |
| přihlášení odmítnuto, v logu `does not satisfy AUTH_LDAP_REQUIRE_GROUP` | uživatel není ve skupině, nebo skupina není pod `AUTH_LDAP_GROUP_SEARCH_BASEDN` | přidat do skupiny / opravit base DN skupin |
| přihlásí se, ale nic nevidí | skupina v NetBoxu nemá oprávnění | Admin → Oprávnění (kap. 2) |
| změna skupiny v AD se neprojeví | skupiny se drží v cache `AUTH_LDAP_CACHE_TIMEOUT` (3600 s) | počkat nejvýš hodinu (cache je ve Valkey, restart NetBoxu ji nesmaže), případně hodnotu snížit |

`LDAP_IGNORE_CERT_ERRORS=true` vypne kontrolu certifikátu. Jen na krátkou zkoušku, provozně ne.
