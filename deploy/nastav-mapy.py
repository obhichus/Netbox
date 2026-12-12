"""Nastavi transformacni mapy pluginu ipfabric_netbox na stav, se kterym import ze site funguje.

Spusteni (root, na NetBox serveru):
    /opt/netbox-offline/deploy/nb-shell.sh /opt/netbox-offline/deploy/nastav-mapy.py
    /opt/netbox-offline/deploy/nb-shell.sh /opt/netbox-offline/deploy/nastav-mapy.py MAPY_JEN_KONTROLA=1

install.sh ho spousti sam pri kazde instalaci a upgradu (vypnuti: NASTAV_MAPY=0 netbox-offline-install).

Vychozi mapy pluginu na siti SZ i v demu selzou (serial NULL, jmeno delsi nez 64 znaku, IP adresy bez
rozhrani). Tady jsou upravene sablony z puvodniho stroje (export-konfigurace/ z 2026-10-24) a relacni mapa
"Interface -> device" z docs/IMPORT-RUTINA.md kap. 9.6. Proc vypadaji takhle: docs/ZNAME-PASTI.md 10.1 az 10.5.

Skript je idempotentni: meni jen pole, ktera se lisi, a vypise puvodni hodnotu (pro pripad, ze ji nekdo
na serveru zamerne zmenil). Meni jen mapy bez skupiny (vychozi sada pluginu). Nic nemaze.
Sloupce nb_serial a nb_name dopocitava commatrix/push_ipf_data.py, mapy bez nej nefunguji.
"""

import os

from django.db import transaction

from ipfabric_netbox.models import IPFabricRelationshipField, IPFabricTransformField, IPFabricTransformMap

JEN_KONTROLA = os.environ.get("MAPY_JEN_KONTROLA") == "1"

# (mapa, cilove pole, sablona); source_field se u sablon nechava prazdny (migrace pluginu 0036)
POLE = [
    ("Device Transform Map", "serial", "{{ object.nb_serial }}"),
    ("Device Transform Map", "name", "{{ object.nb_name }}"),
    (
        "Device Type Transform Map",
        "model",
        "{% if object.model %}{{ object.model | string }}{% else %}"
        "{{ [object.vendor, object.family, object.platform] | select | join(' ') }}{% endif %}",
    ),
    (
        "Device Type Transform Map",
        "slug",
        "{% if object.model %}{{ object.model | string | slugify }}{% else %}"
        "{{ [object.vendor, object.family, object.platform] | select | join('-') | slugify }}{% endif %}",
    ),
    (
        "IP Address Transform Map",
        "assigned_object_id",
        "{% set NAME = object.nameOriginal or object.intName %}{% set SN = object.nb_serial or object.sn %}"
        "{{ dcim.Interface.objects.filter(device__serial=SN, name=NAME).first().pk }}",
    ),
    # Na puvodnim stroji byla jen object.nb_serial; "or object.sn" drzi sloupec sn v seznamu
    # stahovanych sloupcu (past 10.5), stejne jako u IP adres.
    (
        "MAC Address Transform Map",
        "assigned_object_id",
        "{% set NAME = object.nameOriginal or object.intName %}{% set SN = object.nb_serial or object.sn %}"
        "{{ dcim.Interface.objects.filter(device__serial=SN, name=NAME).first().pk }}",
    ),
    (
        "Inventory Transform Map",
        "name",
        "{% if object.name %}{{ object.name | string | truncate(64, True) }}"
        "{% elif object.dscr %}{{ object.dscr | string | truncate(64, True) }}"
        "{% elif object.pid %}{{ (object.pid ~ ' ' ~ (object.sn or '')) | trim | truncate(64, True) }}"
        "{% else %}neznama polozka{% endif %}",
    ),
]

# (mapa, cilove pole, sablona); relace uz ve vychozich mapach existuji, meni se jen sablona
RELACE = [
    # kap. 9.6 ma jen object.nb_serial; "or object.sn" nic nemeni (push_ipf_data.py nb_serial plni vzdy),
    # ale drzi sloupec sn v seznamu stahovanych sloupcu (past 10.5)
    (
        "Interface Transform Map",
        "device",
        "{% set SN = object.nb_serial or object.sn %}{{ dcim.Device.objects.get(serial=SN).pk }}",
    ),
]


def mapa(nazev):
    m = IPFabricTransformMap.objects.filter(name=nazev, group__isnull=True).first()
    if m is None:
        raise SystemExit(f"CHYBA: chybi transformacni mapa '{nazev}' (bez skupiny); je plugin ipfabric_netbox nainstalovany a zmigrovany?")
    return m


zmeny = 0
with transaction.atomic():
    for nazev, cil, sablona in POLE:
        m = mapa(nazev)
        f = IPFabricTransformField.objects.filter(transform_map=m, target_field=cil).first()
        if f is None:
            print(f"NOVE    {nazev} / {cil}")
            if not JEN_KONTROLA:
                IPFabricTransformField.objects.create(transform_map=m, source_field="", target_field=cil, template=sablona)
            zmeny += 1
        elif f.template != sablona or f.source_field:
            print(f"ZMENA   {nazev} / {cil}\n   bylo: source_field={f.source_field!r} template={f.template!r}")
            if not JEN_KONTROLA:
                f.source_field, f.template = "", sablona
                f.save()
            zmeny += 1
        else:
            print(f"OK      {nazev} / {cil}")
    for nazev, cil, sablona in RELACE:
        m = mapa(nazev)
        r = IPFabricRelationshipField.objects.filter(transform_map=m, target_field=cil).first()
        if r is None:
            raise SystemExit(f"CHYBA: v mape '{nazev}' chybi relace '{cil}', zadejte ji rucne podle kap. 9.6")
        if r.template != sablona:
            print(f"ZMENA   {nazev} / relace {cil}\n   bylo: template={r.template!r}")
            if not JEN_KONTROLA:
                r.template = sablona
                r.save()
            zmeny += 1
        else:
            print(f"OK      {nazev} / relace {cil}")

if JEN_KONTROLA:
    print(f"MAPY: jen kontrola, k nastaveni {zmeny} poli")
else:
    print(f"MAPY OK: zmeneno {zmeny} poli")
