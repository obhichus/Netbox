#!/bin/bash
# Kontrola prihlasovani do NetBoxu pres AD/LDAP, bez zmeny v databazi. Navod: docs/LDAP-AD.md
# Pouziti (na NetBox serveru jako root, po nastaveni AUTH_LDAP_* v env/netbox.env a restartu):
#   /opt/netbox-offline/deploy/ldap-test.sh              jen spojeni, TLS a servisni ucet
#   /opt/netbox-offline/deploy/ldap-test.sh jnovak       navic najde uzivatele a jeho skupiny
# Bere presne tu konfiguraci, kterou vidi bezici kontejner netbox (env + ldap/extra.py).
# Heslo uzivatele se nezkousi (to overi az prihlaseni ve webu); ucet se v NetBoxu nezalozi.
set -uo pipefail
CTR=${CTR:-podman}
C=${NETBOX_CONTAINER:-netbox}
UZIVATEL=${1:-}

say() { echo; echo "=== $*"; }
$CTR container exists "$C" 2>/dev/null || $CTR inspect "$C" >/dev/null 2>&1 \
  || { echo "kontejner $C nebezi (systemctl status netbox)"; exit 1; }

say "1. knihovny v obrazu"
$CTR exec "$C" /opt/netbox/venv/bin/python -c \
  "import ldap, django_auth_ldap; print('python-ldap', ldap.__version__, '| django-auth-ldap', django_auth_ldap.__version__)" \
  || { echo "CHYBA: obraz nema knihovny LDAP"; exit 1; }

say "2. TLS spojeni na servery z AUTH_LDAP_SERVER_URI (overeni certifikatu proti LDAP_CA_CERT_FILE)"
# shellcheck disable=SC2016
$CTR exec "$C" bash -c '
  [ -n "${AUTH_LDAP_SERVER_URI:-}" ] || { echo "CHYBA: AUTH_LDAP_SERVER_URI neni nastavena v env/netbox.env"; exit 1; }
  CA=${LDAP_CA_CERT_FILE:-/etc/netbox-ca/ca-bundle.crt}
  for uri in $AUTH_LDAP_SERVER_URI; do
    hp=${uri#*://}; hp=${hp%%/*}; host=${hp%%:*}
    case "$uri" in ldaps://*) port=${hp##*:}; [ "$port" = "$hp" ] && port=636;;
                   *) echo "$uri: neni ldaps://, TLS se netestuje (doporuceno ldaps://...:636)"; continue;; esac
    out=$(timeout 10 openssl s_client -connect "$host:$port" -servername "$host" -CAfile "$CA" \
          -verify_return_error -verify_hostname "$host" </dev/null 2>&1)
    if echo "$out" | grep -q "Verify return code: 0 (ok)"; then
      echo "$host:$port OK, certifikat overen ($(echo "$out" | grep -m1 -o "subject=.*"))"
    else
      echo "$host:$port CHYBA:"; echo "$out" | grep -E -m5 "verify error|errno|Connection refused|timed out|no peer|Verify return|unable" || echo "$out" | tail -5
      echo "  -> firewall (TCP $port), DNS jmeno, nebo chybi CA certifikat AD v env/ca-bundle.crt"
    fi
  done'

say "3. servisni ucet, uzivatel a skupiny (stejny kod jako pri prihlaseni)"
$CTR exec -i -e LDAP_TEST_USER="$UZIVATEL" "$C" /opt/netbox/netbox/manage.py shell 2>/dev/null <<'PY' | grep -vE '^🧬|objects imported|^$'
import os, ldap
from django.conf import settings
from netbox.authentication import LDAPBackend
from django_auth_ldap.backend import _LDAPUser

if not any('LDAPBackend' in b for b in settings.REMOTE_AUTH_BACKEND):
    print("CHYBA: REMOTE_AUTH_BACKEND neni netbox.authentication.LDAPBackend (env/netbox.env)")
    raise SystemExit
if settings.REMOTE_AUTH_ENABLED:
    print("VAROVANI: REMOTE_AUTH_ENABLED=true - prihlaseni hlavickou Remote-User; pro LDAP ma byt false")

b = LDAPBackend()
s = b.settings
print("server:", s.SERVER_URI)
print("bind:  ", s.BIND_DN or "(anonymne)")
try:
    _LDAPUser(b, username='')._bind()   # stejne spojeni a bind jako pri prihlaseni
    print("bind servisniho uctu OK")
except ldap.INVALID_CREDENTIALS:
    print("CHYBA: spatne jmeno nebo heslo servisniho uctu (AUTH_LDAP_BIND_DN / AUTH_LDAP_BIND_PASSWORD)"); raise SystemExit
except ldap.SERVER_DOWN as e:
    print("CHYBA: server nedostupny nebo TLS selhalo:", e.args[0].get('info') or e.args[0].get('desc')); raise SystemExit
except ldap.LDAPError as e:
    print("CHYBA:", e); raise SystemExit

def dns(q):
    if q is None:
        return []
    if isinstance(q, str):
        return [q]
    out = []
    for c in q.children:
        out.extend(dns(c))
    return out

jmeno = os.environ.get('LDAP_TEST_USER')
if not jmeno:
    print("(zadejte jmeno uzivatele jako parametr pro kontrolu uzivatele a skupin)")
    raise SystemExit

u = _LDAPUser(b, username=jmeno)
if u.dn is None:
    print(f"CHYBA: uzivatel {jmeno} nenalezen pod {s.USER_SEARCH.base_dn} ({s.USER_SEARCH.filterstr})")
    raise SystemExit
a = u.attrs
v = lambda k: (a.get(k) or [''])[0]
print("uzivatel:", u.dn)
print("  jmeno:", v('givenname'), v('sn'), "| mail:", v('mail'))
skupiny = sorted(u.group_names)
print("  skupiny pod", s.GROUP_SEARCH.base_dn, f"({len(skupiny)}):", ", ".join(skupiny) or "-")
dn_skupin = u.group_dns
req = s.REQUIRE_GROUP
pristup = True if req is None else any(g.lower() in dn_skupin for g in dns(req))
print("  smi se prihlasit (AUTH_LDAP_REQUIRE_GROUP_DN):", "ANO" if pristup else "NE")
sup = s.USER_FLAGS_BY_GROUP.get('is_superuser')
print("  superuzivatel (AUTH_LDAP_IS_SUPERUSER_DN):", "ANO" if sup is not None and any(g.lower() in dn_skupin for g in dns(sup)) else "NE")
if s.MIRROR_GROUPS or s.FIND_GROUP_PERMS:
    from users.models import Group
    existujici = set(Group.objects.filter(name__in=skupiny).values_list('name', flat=True))
    print("  skupiny NetBoxu se stejnym nazvem (z nich ma prava):", ", ".join(sorted(existujici)) or "zadna - zalozte je v Admin > Skupiny")
PY
