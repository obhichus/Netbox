#!/bin/bash
# Test instalacniho balicku na RHEL9-kompatibilnim systemu (Rocky Linux 9 se systemd) v kontejneru.
# Pouziti (stroj s dockerem a internetem): ./test/rhel9-e2e.sh dist/netbox-offline-YYYYMMDD
#   Kdyz je v dist/ i RPM (build/build-rpm.sh), instaluje se z RPM jako v release.
#   1. spusti Rocky 9 se systemd, nainstaluje container-tools (jako z DVD RHEL9)
#   2. ODPOJI sit a pak postupuje presne podle README: cat casti, sha256sum -c, tar, install.sh
#   3. overi NetBox, pluginy, skripty matice, superuzivatele, zalohu a konfigurator IP Fabricu
set -euo pipefail
BASE=${1:?cesta k balicku bez pripony, napr. dist/netbox-offline-20261011}
DIST=$(cd "$(dirname "$BASE")" && pwd); NAME=$(basename "$BASE")
IMG=${EL9_IMAGE:-docker.io/rockylinux/rockylinux:9-ubi-init}
C=rhel9-test
say() { echo; echo "=== $*"; }
x() { docker exec "$C" bash -lc "$*"; }
dump() {
  echo "=== SELHALO - logy"
  docker exec "$C" bash -c 'systemctl --no-pager --plain list-units "netbox*"; podman ps -a;
    for u in netbox netbox-worker netbox-postgres netbox-redis; do echo "--- $u"; journalctl -u $u --no-pager -n 80; done' || true
}
trap 'rc=$?; [ $rc -eq 0 ] || dump; exit $rc' EXIT

docker rm -f "$C" >/dev/null 2>&1 || true
docker volume rm -f rhel9-containers >/dev/null 2>&1 || true
say "start $IMG"
docker run -d --name "$C" --hostname rhel9 --privileged --cgroupns=host \
  -v /sys/fs/cgroup:/sys/fs/cgroup:rw -v rhel9-containers:/var/lib/containers \
  -v "$DIST":/media/balik:ro --tmpfs /run --tmpfs /tmp "$IMG" >/dev/null
for _ in $(seq 30); do x 'systemctl is-system-running 2>/dev/null' | grep -qE 'running|degraded' && break; sleep 2; done
x 'cat /etc/redhat-release'

say "dnf install container-tools (na RHEL9 z DVD)"
x 'dnf -y -q install container-tools firewalld tar hostname procps-ng && systemctl enable --now firewalld && podman --version'

say "odpojuji sit, dal uz offline"
for n in $(docker inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$C"); do
  docker network disconnect "$n" "$C"
done
x '! curl -s -m 5 https://registry-1.docker.io >/dev/null' && echo "offline OK"

say "postup z README"
x "mkdir -p /root/instalace && cd /root/instalace && cp /media/balik/$NAME.tar.gz.part-* /media/balik/$NAME.sha256 . \
   && cat $NAME.tar.gz.part-* > $NAME.tar.gz \
   && sha256sum -c $NAME.sha256 && tar xzf $NAME.tar.gz"
RPM=$(cd "$DIST" && ls netbox-offline-*.rpm 2>/dev/null | head -1 || true)
if [ -n "$RPM" ]; then
  say "instalace z RPM: dnf install ./$RPM && netbox-offline-install"
  x "dnf install -y --disablerepo='*' /media/balik/$RPM && netbox-offline-install"
else
  x "cd /root/instalace/$NAME && ./deploy/install.sh"
fi

say "kontroly"
x 'systemctl --no-pager --plain list-units "netbox*" batfish.service'
x 'curl -sf -o /dev/null -w "login HTTP %{http_code}\n" http://127.0.0.1:8000/login/'
x 'firewall-cmd --list-ports | grep -q 8000/tcp && echo "firewalld 8000 OK"'
x 'podman exec netbox /opt/netbox/netbox/manage.py shell -c "
from django.conf import settings; from extras.models import ScriptModule
print(\"PLUGINY\", settings.PLUGINS)
print(\"SKRIPTY\", sorted(n for m in ScriptModule.objects.all() for n in m.scripts.values_list(\"name\", flat=True)))
" 2>/dev/null | grep -E "PLUGINY|SKRIPTY"'
x 'podman exec netbox /opt/netbox/netbox/manage.py shell -c "
from django.contrib.auth import get_user_model; U=get_user_model()
U.objects.filter(username=\"admin\").exists() or U.objects.create_superuser(\"admin\",\"a@b.c\",\"test-heslo-123\"); print(\"SUPERUSER OK\")
" 2>/dev/null | grep OK'

say "LDAP/AD: knihovny a configuration/ldap_extra.py v kontejneru (bez AD serveru, jen nacteni)"
x 'podman exec netbox test -f /etc/netbox/config/ldap/extra.py && podman exec netbox /opt/netbox/netbox/manage.py shell -c "
from netbox.authentication import LDAPBackend; b = LDAPBackend(); print(\"LDAP OK\", type(b.settings.GROUP_TYPE).__name__)
" 2>/dev/null | grep "LDAP OK"'

say "transformacni mapy (nastavil install.sh)"
x '/opt/netbox-offline/deploy/nb-shell.sh /opt/netbox-offline/deploy/nastav-mapy.py MAPY_JEN_KONTROLA=1 2>/dev/null' | tee /dev/stderr | grep -q "k nastaveni 0 poli"
x 'podman exec netbox /opt/netbox/netbox/manage.py shell -c "
from ipfabric_netbox.models import IPFabricTransformField as F
print(\"SERIAL\", F.objects.get(transform_map__name=\"Device Transform Map\", transform_map__group=None, target_field=\"serial\").template)
" 2>/dev/null' | tee /dev/stderr | grep -q "SERIAL {{ object.nb_serial }}"

say "zaloha"
x '/opt/netbox-offline/deploy/backup.sh && ls -la /opt/netbox-offline/backups | tail -3'

say "konfigurator IP Fabricu (verze 7.5, server neni dostupny -> ocekavany kod 2)"
x 'printf "IPF_URL=https://ipfabric.test.invalid\nIPF_VERSION=7.5\nIPF_CA=\nIPF_SOURCE_NAME=test\nIPF_SOURCE_TYPE=remote\n" > /opt/netbox-offline/env/ipfabric.conf'
set +e; x '/opt/netbox-offline/deploy/configure-ipfabric.py --apply' 2>&1 | tee /tmp/konfigurator.log; rc=${PIPESTATUS[0]}; set -e
[ "$rc" = 2 ] || { echo "konfigurator: neocekavany kod $rc"; exit 1; }
# spojeni ma selhat na siti (server neexistuje), ne na chybe v SDK
grep "SPOJENI SELHALO" /tmp/konfigurator.log | grep -Eq "Connect|Name|resolve|Errno|Timeout" \
  || { echo "konfigurator: spojeni selhalo z jineho duvodu nez sit"; exit 1; }
x 'grep -h ^Image= /etc/containers/systemd/netbox.container /etc/containers/systemd/netbox-worker.container'
x 'podman exec netbox /opt/netbox/venv/bin/python -c "import ipfabric; print(\"SDK v bezicim NetBoxu\", ipfabric.__version__)"' | tee /dev/stderr | grep -q " 7\.5\."
x 'podman exec netbox /opt/netbox/venv/bin/python /opt/ipfabric-wheels/check.py' | tee /dev/stderr | grep -q "SDK 7\.5\.[0-9]* OK"
x 'curl -sf -o /dev/null -w "login po prepnuti HTTP %{http_code}\n" http://127.0.0.1:8000/login/'

say "upgrade: znovu netbox-offline-install nad bezici instalaci (data, admin, zaloha, mapy)"
# rozbit jednu mapu, upgrade ji ma vratit
x 'podman exec netbox /opt/netbox/netbox/manage.py shell -c "
from ipfabric_netbox.models import IPFabricTransformField as F
F.objects.filter(transform_map__name=\"Device Transform Map\", target_field=\"name\").update(source_field=\"hostname\", template=\"\")
" 2>/dev/null'
PRED=$(x 'ls -1d /opt/netbox-offline/backups/*/ | wc -l')
if [ -n "$RPM" ]; then x 'netbox-offline-install' | tee /tmp/upgrade.log; else x "cd /root/instalace/$NAME && ./deploy/install.sh" | tee /tmp/upgrade.log; fi
grep -q "upgrade: zaloha pred zmenou" /tmp/upgrade.log || { echo "upgrade neudelal zalohu"; exit 1; }
PO=$(x 'ls -1d /opt/netbox-offline/backups/*/ | wc -l'); [ "$PO" -gt "$PRED" ] || { echo "pocet zaloh se nezvysil ($PRED -> $PO)"; exit 1; }
grep -q "ZMENA   Device Transform Map / name" /tmp/upgrade.log || { echo "upgrade nevratil mapu"; exit 1; }
x 'podman exec netbox /opt/netbox/netbox/manage.py shell -c "
from django.contrib.auth import get_user_model; print(\"ADMIN PO UPGRADU\", get_user_model().objects.filter(username=\"admin\").exists())
" 2>/dev/null' | grep -q "ADMIN PO UPGRADU True"
x 'grep -h ^Image= /etc/containers/systemd/netbox.container' | tee /dev/stderr | grep -q localhost/netbox-ipfabric
x 'curl -sf -o /dev/null -w "login po upgradu HTTP %{http_code}\n" http://127.0.0.1:8000/login/'

say "VSE OK"
