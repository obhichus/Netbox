# Prihlasovani do NetBoxu pres Active Directory (LDAP). Navod: docs/LDAP-AD.md
#
# V kontejneru je to /etc/netbox/config/ldap/extra.py (mount v quadlet/netbox.container).
# Obraz netbox-docker nejdriv nacte svuj ldap_config.py (vsechny AUTH_LDAP_* z env/netbox.env)
# a tento soubor pak prepise jen to, co pres env nejde nebo co je pro AD potreba jinak.
# Dokud v env/netbox.env neni REMOTE_AUTH_BACKEND=netbox.authentication.LDAPBackend,
# NetBox tento soubor vubec nepouzije.
#
# Vse se ridi promennymi v env/netbox.env, tady se nic nemeni:
#   AUTH_LDAP_REQUIRE_GROUP_DN   skupina (nebo vic skupin oddelenych ";"), bez clenstvi nelze
#                                se prihlasit
#   AUTH_LDAP_IS_SUPERUSER_DN    skupina (nebo vic skupin oddelenych ";") se superuzivatelem
#   AUTH_LDAP_GROUP_TYPE         vychozi NestedActiveDirectoryGroupType (vnorene skupiny AD)
#   AUTH_LDAP_DEBUG=true         podrobny log prihlasovani do "podman logs netbox"
from os import environ

from django_auth_ldap.config import LDAPGroupQuery, NestedActiveDirectoryGroupType


def _skupiny(nazev):
    """Seznam DN z promenne; DN obsahuji carky, proto se oddeluji strednikem."""
    return [s.strip() for s in environ.get(nazev, '').split(';') if s.strip()]


def _dotaz(dns):
    """Clenstvi v kterekoli z uvedenych skupin (LDAPGroupQuery | LDAPGroupQuery ...)."""
    dotaz = None
    for dn in dns:
        dotaz = LDAPGroupQuery(dn) if dotaz is None else dotaz | LDAPGroupQuery(dn)
    return dotaz


# AD: clenstvi se cte z atributu "member" skupin vcetne vnorenych skupin.
# Bez promenne AUTH_LDAP_GROUP_TYPE plati tato hodnota (obraz by jinak pouzil GroupOfNamesType,
# ktery v AD vnorene skupiny nevidi).
if not environ.get('AUTH_LDAP_GROUP_TYPE'):
    AUTH_LDAP_GROUP_TYPE = NestedActiveDirectoryGroupType()

_pristup = _skupiny('AUTH_LDAP_REQUIRE_GROUP_DN')
_superuzivatel = _skupiny('AUTH_LDAP_IS_SUPERUSER_DN')

# Prihlasit se smi jen clen nektere skupiny z AUTH_LDAP_REQUIRE_GROUP_DN.
AUTH_LDAP_REQUIRE_GROUP = _dotaz(_pristup)

# NetBox 4.x uz nema priznak is_staff (obraz ho jinak plni z AUTH_LDAP_IS_ADMIN_DN), staci
# is_active a is_superuser. Ostatni prava se v NetBoxu davaji skupinam (Admin > Skupiny),
# ktere se jmenuji stejne jako skupiny v AD (AUTH_LDAP_FIND_GROUP_PERMS / AUTH_LDAP_MIRROR_GROUPS).
AUTH_LDAP_USER_FLAGS_BY_GROUP = {}
if _pristup:
    AUTH_LDAP_USER_FLAGS_BY_GROUP['is_active'] = _dotaz(_pristup)
if _superuzivatel:
    AUTH_LDAP_USER_FLAGS_BY_GROUP['is_superuser'] = _dotaz(_superuzivatel)

# Vypis prubehu prihlaseni (hledani uzivatele, skupiny, chyby TLS) do logu kontejneru.
if environ.get('AUTH_LDAP_DEBUG', 'false').lower() == 'true':
    import logging

    _log = logging.getLogger('django_auth_ldap')
    _log.addHandler(logging.StreamHandler())
    _log.setLevel(logging.DEBUG)
