#!/usr/bin/env python3
# NetKit · Copyright (c) 2026 Luis Miguel de Frutos Herrero · Licencia MIT (ver LICENSE)
# SPDX-License-Identifier: MIT
"""containerlab_inventory.py — Genera inventory.csv a partir de un laboratorio de Containerlab.

    sudo containerlab inspect --all --format json | python3 containerlab_inventory.py > inventory.csv

Asigna el device_type de Netmiko según el tipo de nodo (o su nombre) y pone un grupo por fabricante
(lab-cisco, lab-exos…), para usar credenciales distintas con NETKIT_USER_LAB_CISCO, etc.
Los nodos que no son equipos de red (linux, frr…) se ignoran y se avisan por la salida de error.
"""
import ipaddress
import json
import sys

# (texto en el tipo de nodo o en el nombre) -> (device_type, comando de configuración, grupo)
RULES = [
    ("exos", "extreme_exos", "", "lab-exos"),
    ("iol", "cisco_ios", "", "lab-cisco"),
    ("csr", "cisco_xe", "", "lab-cisco"),
    ("c8000", "cisco_xe", "", "lab-cisco"),
    ("cat9kv", "cisco_xe", "", "lab-cisco"),
    ("n9kv", "cisco_nxos", "", "lab-cisco"),
    ("xrd", "cisco_xr", "show running-config", "lab-cisco"),
    ("xrv", "cisco_xr", "show running-config", "lab-cisco"),
    ("srlinux", "nokia_srl", "info flat", "lab-srl"),
    ("aoscx", "aruba_aoscx", "", "lab-aruba"),
    ("vmx", "juniper_junos", "", "lab-juniper"),
    ("vjunos", "juniper_junos", "", "lab-juniper"),
    ("fortios", "fortinet", "", "lab-fortinet"),
    ("huawei", "huawei", "", "lab-huawei"),
    ("mikrotik", "mikrotik_routeros", "", "lab-mikrotik"),
    ("routeros", "mikrotik_routeros", "", "lab-mikrotik"),
]


def nodes_of(data):
    if isinstance(data, dict) and "containers" in data:
        return data["containers"]
    if isinstance(data, dict):
        return [n for lab in data.values() if isinstance(lab, list) for n in lab]
    return data


def main() -> int:
    nodes = nodes_of(json.load(sys.stdin))
    # Algunos nodos (SR Linux) comparten la red de un contenedor gemelo "<nombre>-netns": su IP es la de ese
    netns_ip = {n["name"][:-len("-netns")]: n.get("ipv4_address") for n in nodes if n.get("name", "").endswith("-netns")}
    print("name,host,device_type,port,command,group")
    found = 0
    for n in nodes:
        name, kind = n.get("name", ""), n.get("kind", "").lower()
        if name.endswith("-netns"):
            continue
        if name in netns_ip and not str(n.get("ipv4_address", "")).split("/")[0].count("."):
            n = {**n, "ipv4_address": netns_ip[name]}
        rule = next((r for r in RULES if r[0] in kind or r[0] in name.lower()), None)
        ip = (n.get("ipv4_address") or "").split("/")[0]
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            if rule:
                print(f"# sin IP de gestión: {name} ({kind}, '{n.get('ipv4_address')}')", file=sys.stderr)
            ip = ""
        if rule and ip:
            print(f"{name},{ip},{rule[1]},22,{rule[2]},{rule[3]}")
            found += 1
        elif not rule:
            print(f"# ignorado: {name} ({kind})", file=sys.stderr)
    print(f"# {found} equipo(s) de red en el inventario", file=sys.stderr)
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main())
