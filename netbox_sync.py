#!/usr/bin/env python3
# NetKit · Copyright (c) 2026 Luis Miguel de Frutos Herrero · Licencia MIT (ver LICENSE)
# SPDX-License-Identifier: MIT
"""netbox_sync.py — Sincroniza NetKit con NetBox, en los dos sentidos.

NetBox es la fuente de verdad de lo que *debería* haber; NetKit lee lo que *hay*. Las
configuraciones siguen versionadas en git: en NetBox solo se apunta la fecha de la última copia.

  exportar   NetBox → NetKit   genera inventory.csv a partir de los equipos de NetBox
  importar   NetKit → NetBox   vuelca número de serie, versión y fecha de copia desde inventory.py
  preparar                     crea en NetBox los campos personalizados que usa NetKit

Por defecto solo muestra lo que haría; los cambios en NetBox se aplican con --apply.
Solo usa la librería estándar de Python (no hace falta instalar nada más).

    export NETBOX_URL=https://netbox.ejemplo.local
    export NETBOX_TOKEN=...            # token con permiso de escritura solo para importar/preparar
    python3 netbox_sync.py exportar -o inventory.csv --group-by role
    python3 netbox_sync.py preparar --apply
    python3 netbox_sync.py importar -i inventario/2027-01-20/inventario.csv --site lab --apply
"""
from __future__ import annotations

import argparse
import csv
import getpass
import ipaddress
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

# ---------------------------------------------------------------- correspondencias
# device_type de Netmiko → fabricante en NetBox (para crear equipos que aún no existen)
MANUFACTURERS = {
    "cisco": "Cisco", "extreme": "Extreme Networks", "huawei": "Huawei", "hp": "HPE",
    "aruba": "HPE Aruba Networking", "juniper": "Juniper Networks", "fortinet": "Fortinet",
    "paloalto": "Palo Alto Networks", "mikrotik": "MikroTik", "nokia": "Nokia", "arista": "Arista",
}

# Pistas para deducir el device_type de Netmiko a partir de la plataforma de NetBox (nombre o slug).
# Se recorren en orden: las más concretas primero.
PLATFORM_HINTS = [
    (r"nx-?os|nexus", "cisco_nxos"), (r"ios[\s_-]?xe|iosxe", "cisco_xe"), (r"ios[\s_-]?xr", "cisco_xr"),
    (r"\basa\b", "cisco_asa"), (r"\bios\b|cisco", "cisco_ios"),
    (r"exos|extreme", "extreme_exos"), (r"vrp|huawei", "huawei"),
    (r"aos-?cx|aoscx", "aruba_aoscx"), (r"aruba", "aruba_os"),
    (r"comware", "hp_comware"), (r"procurve|provision", "hp_procurve"),
    (r"junos|juniper", "juniper_junos"), (r"fortios|fortigate|fortinet", "fortinet"),
    (r"pan-?os|palo", "paloalto_panos"), (r"routeros|mikrotik", "mikrotik_routeros"),
    (r"srl|sr linux|sr-linux", "nokia_srl"), (r"\beos\b|arista", "arista_eos"),
]

# Campos personalizados que usa NetKit en los equipos de NetBox
CUSTOM_FIELDS = {
    "netkit_device_type": "Driver de Netmiko que usa NetKit (cisco_xe, extreme_exos…)",
    "netkit_version": "Versión de software leída por NetKit",
    "netkit_last_inventory": "Fecha del último inventario de NetKit",
    "netkit_last_backup": "Fecha de la última copia de configuración de NetKit",
}

CSV_HEADER = ["name", "host", "device_type", "port", "command", "group"]


def manufacturer_for(device_type: str) -> str:
    return MANUFACTURERS.get(device_type.split("_")[0], device_type.split("_")[0].capitalize())


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", text.lower()).strip("-")[:100] or "sin-nombre"


def guess_device_type(dev: dict) -> str:
    """device_type de Netmiko de un equipo de NetBox: campo personalizado, plataforma o fabricante."""
    cf = (dev.get("custom_fields") or {}).get("netkit_device_type")
    if cf:
        return cf.strip()
    candidates = []
    plat = dev.get("platform") or {}
    candidates += [plat.get("name", ""), plat.get("slug", "")]
    dt = dev.get("device_type") or {}
    candidates.append(((dt.get("manufacturer") or {}).get("name", "")))
    for text in candidates:
        if not text:
            continue
        low = text.lower()
        if re.fullmatch(r"[a-z]+_[a-z0-9_]+", low):          # ya es un device_type de Netmiko
            return low
        for pattern, dtype in PLATFORM_HINTS:
            if re.search(pattern, low):
                return dtype
    return ""


def primary_host(dev: dict) -> str:
    ip = dev.get("primary_ip4") or dev.get("primary_ip") or {}
    addr = ip.get("address", "")
    return addr.split("/")[0] if addr else ""


# ---------------------------------------------------------------- cliente de la API
class NetBoxError(Exception):
    pass


class NetBox:
    """Cliente mínimo de la API REST de NetBox (solo librería estándar)."""

    def __init__(self, url: str, token: str, verify: bool = True, timeout: int = 30):
        self.base = url.rstrip("/") + "/api"
        self.token = token
        self.timeout = timeout
        self.ctx = None if verify else ssl._create_unverified_context()  # noqa: S323 (solo laboratorio)

    def _req(self, method: str, url: str, data: dict | None = None) -> dict:
        if not url.startswith("http"):
            url = self.base + url
        body = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(url, data=body, method=method, headers={
            "Authorization": self.auth_header(), "Accept": "application/json",
            "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:400]
            if e.code == 403:
                raise NetBoxError(f"{method} {url}: sin permiso (403). ¿El token es válido, completo (nbt_…) y con escritura?") from e
            raise NetBoxError(f"{method} {url}: HTTP {e.code} {detail}") from e
        except urllib.error.URLError as e:
            raise NetBoxError(f"No se puede conectar con NetBox ({url}): {e.reason}") from e

    def auth_header(self) -> str:
        """Tokens v2 de NetBox 4.5+ (nbt_<clave>.<secreto>) van con Bearer; los v1 antiguos, con Token."""
        return f"Bearer {self.token}" if self.token.startswith("nbt_") else f"Token {self.token}"

    def get(self, path: str, **params) -> dict:
        q = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")}, doseq=True)
        return self._req("GET", path + (("?" + q) if q else ""))

    def all(self, path: str, **params) -> list[dict]:
        params.setdefault("limit", 200)
        page = self.get(path, **params)
        out = list(page.get("results", []))
        while page.get("next"):
            page = self._req("GET", page["next"])
            out += page.get("results", [])
        return out

    def first(self, path: str, **params) -> dict | None:
        res = self.get(path, **params).get("results", [])
        return res[0] if res else None

    def post(self, path: str, data: dict) -> dict:
        return self._req("POST", path, data)

    def patch(self, path: str, data: dict) -> dict:
        return self._req("PATCH", path, data)

    def version(self) -> str:
        try:
            return self.get("/status/").get("netbox-version", "")
        except NetBoxError:
            return ""


# ---------------------------------------------------------------- NetBox → NetKit
def export_inventory(nb, site=None, role=None, tag=None, status="active", group_by="role"):
    """Devuelve (filas para inventory.csv, omitidos [(nombre, motivo)])."""
    devices = nb.all("/dcim/devices/", site=site, role=role, tag=tag, status=status)
    rows, skipped = [], []
    for d in sorted(devices, key=lambda x: x.get("name") or ""):
        name = d.get("name") or ""
        if not name:
            skipped.append((f"id {d.get('id')}", "sin nombre"))
            continue
        host = primary_host(d)
        if not host:
            skipped.append((name, "sin IP principal"))
            continue
        dtype = guess_device_type(d)
        if not dtype:
            skipped.append((name, "no sé su device_type: rellena el campo netkit_device_type o la plataforma"))
            continue
        if group_by == "site":
            grp = (d.get("site") or {}).get("slug", "")
        elif group_by == "tag":
            grp = ((d.get("tags") or [{}])[0]).get("slug", "") if d.get("tags") else ""
        else:
            grp = ((d.get("role") or d.get("device_role") or {}).get("slug", ""))
        rows.append({"name": name, "host": host, "device_type": dtype, "port": 22, "command": "", "group": grp})
    return rows, skipped


def write_inventory(rows, skipped, path: Path, source: str) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        f.write(f"# Generado desde NetBox ({source}) el {date.today()} con netbox_sync.py. Sin contraseñas.\n")
        for name, why in skipped:
            f.write(f"# omitido: {name} · {why}\n")
        w = csv.DictWriter(f, fieldnames=CSV_HEADER)
        w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------- NetKit → NetBox
def read_netkit_inventory(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r.get("status") == "OK" and r.get("name")]


def last_backups(backups_dir: str | None) -> dict[str, str]:
    """Fecha (AAAA-MM-DD) de la última copia de cada equipo, según las carpetas de backups/."""
    out: dict[str, str] = {}
    if not backups_dir or not Path(backups_dir).is_dir():
        return out
    for day in sorted(p for p in Path(backups_dir).iterdir() if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name)):
        for cfg in day.glob("*.cfg"):
            out[cfg.stem] = day.name
    return out


def inventory_date(path: str) -> str:
    m = re.search(r"\d{4}-\d{2}-\d{2}", str(Path(path).resolve()))
    return m.group(0) if m else str(date.today())


class Plan:
    """Cambios previstos en NetBox; se imprimen siempre y se aplican solo con --apply."""

    def __init__(self):
        self.lines: list[str] = []
        self.counts = {"crear": 0, "actualizar": 0, "igual": 0, "omitir": 0}

    def add(self, kind: str, text: str) -> None:
        self.counts[kind] += 1
        self.lines.append(f"  {kind.upper():10} {text}")


def ensure(nb, apply: bool, path: str, lookup: dict, create: dict, label: str, plan_notes: list[str]) -> dict | None:
    """Busca un objeto auxiliar (fabricante, modelo, rol, plataforma) y lo crea si falta."""
    obj = nb.first(path, **lookup)
    if obj:
        return obj
    plan_notes.append(f"  CREAR      {label}")
    if not apply:
        return None
    return nb.post(path, create)


def import_inventory(nb, rows, *, site=None, role="red", create=False, apply=False,
                     backups=None, inv_date=None, has_cf=True) -> Plan:
    plan = Plan()
    notes: list[str] = []
    site_obj = nb.first("/dcim/sites/", slug=site) if site else None
    if create and not site_obj:
        raise NetBoxError(f"El sitio '{site}' no existe en NetBox: créalo antes o indica otro con --site "
                          "(NetKit no crea sitios).")
    cache: dict[tuple, dict | None] = {}

    def aux(key, path, lookup, data, label):
        if key not in cache:
            cache[key] = ensure(nb, apply, path, lookup, data, label, notes)
        return cache[key]

    for r in rows:
        name, dtype = r["name"], r.get("device_type", "")
        dev = nb.first("/dcim/devices/", name=name)
        wanted_cf = {"netkit_device_type": dtype, "netkit_version": r.get("version", ""),
                     "netkit_last_inventory": inv_date or str(date.today())}
        bkey = re.sub(r"[^A-Za-z0-9._-]", "_", name)      # mismo nombre de fichero que backup_configs.py
        if backups and bkey in backups:
            wanted_cf["netkit_last_backup"] = backups[bkey]
        if not has_cf:
            wanted_cf = {}

        if dev:
            changes = {}
            if r.get("serial") and (dev.get("serial") or "") != r["serial"]:
                changes["serial"] = r["serial"]
            cur_cf = dev.get("custom_fields") or {}
            cf_changes = {k: v for k, v in wanted_cf.items() if v and (cur_cf.get(k) or "") != v}
            if cf_changes:
                changes["custom_fields"] = cf_changes
            if not changes:
                plan.add("igual", name)
                continue
            desc = []
            if "serial" in changes:
                desc.append(f"serie {dev.get('serial') or '—'} → {changes['serial']}")
            for k, v in cf_changes.items():
                desc.append(f"{k.replace('netkit_', '')} {cur_cf.get(k) or '—'} → {v}")
            plan.add("actualizar", f"{name}: " + "; ".join(desc))
            if apply:
                nb.patch(f"/dcim/devices/{dev['id']}/", changes)
            continue

        if not create:
            plan.add("omitir", f"{name}: no existe en NetBox (usa --create y --site para darlo de alta)")
            continue

        model = r.get("model") or "Desconocido"
        manu_name = manufacturer_for(dtype)
        manu = aux(("manu", manu_name), "/dcim/manufacturers/", {"slug": slugify(manu_name)},
                   {"name": manu_name, "slug": slugify(manu_name)}, f"fabricante {manu_name}")
        dt_slug = slugify(f"{manu_name}-{model}")
        dtyp = aux(("dt", dt_slug), "/dcim/device-types/", {"slug": dt_slug},
                   {"manufacturer": (manu or {}).get("id"), "model": model, "slug": dt_slug},
                   f"modelo {manu_name} {model}") if (manu or not apply) else None
        role_obj = aux(("role", role), "/dcim/device-roles/", {"slug": slugify(role)},
                       {"name": role, "slug": slugify(role), "color": "2196f3"}, f"rol {role}")
        plat = aux(("plat", dtype), "/dcim/platforms/", {"slug": slugify(dtype)},
                   {"name": dtype, "slug": slugify(dtype), "manufacturer": (manu or {}).get("id")},
                   f"plataforma {dtype}")
        plan.add("crear", f"{name}: {manu_name} {model} · serie {r.get('serial') or '—'} · "
                          f"{r.get('version') or '—'} · IP {r.get('host')} · sitio {site} · rol {role}")
        if not apply:
            continue
        new = nb.post("/dcim/devices/", {
            "name": name, "device_type": dtyp["id"], "role": role_obj["id"], "site": site_obj["id"],
            "platform": plat["id"], "serial": r.get("serial", ""), "status": "active",
            **({"custom_fields": wanted_cf} if wanted_cf else {})})
        _assign_primary_ip(nb, new, r.get("host", ""))

    plan.lines = notes + plan.lines
    return plan


def _assign_primary_ip(nb, dev: dict, host: str) -> None:
    """Crea la interfaz virtual «gestion» con la IP de gestión y la marca como IP principal."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return  # el inventario usa un nombre DNS, no una IP: se deja como está
    prefix = 32 if ip.version == 4 else 128
    existing = nb.first("/ipam/ip-addresses/", address=str(ip))
    if existing and existing.get("assigned_object_id"):
        return  # ya está asignada a otro objeto: no se toca
    iface = nb.post("/dcim/interfaces/", {"device": dev["id"], "name": "gestion", "type": "virtual",
                                          "description": "Gestión (creada por NetKit)"})
    data = {"assigned_object_type": "dcim.interface", "assigned_object_id": iface["id"]}
    if existing:
        ip_obj = nb.patch(f"/ipam/ip-addresses/{existing['id']}/", data)
    else:
        ip_obj = nb.post("/ipam/ip-addresses/", {"address": f"{ip}/{prefix}", "status": "active", **data})
    nb.patch(f"/dcim/devices/{dev['id']}/", {f"primary_ip{ip.version}": ip_obj["id"]})


# ---------------------------------------------------------------- campos personalizados
def missing_custom_fields(nb) -> list[str]:
    return [n for n in CUSTOM_FIELDS if not nb.first("/extras/custom-fields/", name=n)]


def create_custom_fields(nb, names: list[str]) -> None:
    for n in names:
        data = {"name": n, "label": n.replace("netkit_", "NetKit ").replace("_", " "), "type": "text",
                "description": CUSTOM_FIELDS[n], "group_name": "NetKit", "required": False}
        try:   # NetBox 4.x
            nb.post("/extras/custom-fields/", {**data, "object_types": ["dcim.device"]})
        except NetBoxError:   # NetBox 3.x
            nb.post("/extras/custom-fields/", {**data, "content_types": ["dcim.device"]})


# ---------------------------------------------------------------- línea de comandos
def connect(args) -> NetBox:
    url = args.url or os.environ.get("NETBOX_URL") or input("URL de NetBox (https://…): ").strip()
    token = os.environ.get("NETBOX_TOKEN") or getpass.getpass("Token de la API de NetBox: ")
    if not url or not token:
        raise NetBoxError("Faltan la URL o el token de NetBox (NETBOX_URL y NETBOX_TOKEN).")
    nb = NetBox(url, token, verify=not args.insecure)
    ver = nb.version()
    print(f"NetBox {ver or '(versión desconocida)'} · {url}")
    return nb


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Sincroniza NetKit con NetBox (exportar inventario, importar datos).")
    ap.add_argument("--url", help="URL de NetBox (o variable NETBOX_URL); el token va en NETBOX_TOKEN o se pide")
    ap.add_argument("--insecure", action="store_true", help="no verificar el certificado (solo laboratorio)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("exportar", help="NetBox → inventory.csv de NetKit")
    e.add_argument("-o", "--output", default="inventory.csv")
    e.add_argument("--site", help="slug del sitio")
    e.add_argument("--role", help="slug del rol")
    e.add_argument("--tag", help="slug de la etiqueta")
    e.add_argument("--status", default="active", help="estado de los equipos (por defecto active)")
    e.add_argument("--group-by", choices=["role", "site", "tag"], default="role",
                   help="qué usar como columna group del inventario")
    e.add_argument("--force", action="store_true", help="sobrescribir el fichero si ya existe")

    i = sub.add_parser("importar", help="inventario de NetKit → NetBox (serie, versión, fechas)")
    i.add_argument("-i", "--inventory", required=True, help="inventario.csv generado por inventory.py")
    i.add_argument("--backups", default="backups", help="carpeta de copias, para la fecha de la última copia")
    i.add_argument("--create", action="store_true", help="dar de alta los equipos que no existan en NetBox")
    i.add_argument("--site", help="slug del sitio para los equipos nuevos (obligatorio con --create)")
    i.add_argument("--role", default="red", help="rol para los equipos nuevos (por defecto «red»)")
    i.add_argument("--apply", action="store_true", help="aplicar los cambios (sin esto solo se muestran)")

    p = sub.add_parser("preparar", help="crear en NetBox los campos personalizados de NetKit")
    p.add_argument("--apply", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "importar" and args.create and not args.site:
        ap.error("--create necesita --site (el sitio de NetBox donde dar de alta los equipos)")
    try:
        nb = connect(args)
        if args.cmd == "exportar":
            out = Path(args.output)
            if out.exists() and not args.force:
                print(f"{out} ya existe: usa --force para sobrescribirlo u -o para otro nombre.")
                return 1
            rows, skipped = export_inventory(nb, args.site, args.role, args.tag, args.status, args.group_by)
            write_inventory(rows, skipped, out, nb.base.removesuffix("/api"))
            print(f"\n{len(rows)} equipo(s) en {out}" + (f" · {len(skipped)} omitido(s):" if skipped else ""))
            for name, why in skipped:
                print(f"  {name}: {why}")
            return 0

        missing = missing_custom_fields(nb)
        if args.cmd == "preparar":
            if not missing:
                print("Los campos personalizados de NetKit ya existen. Nada que hacer.")
                return 0
            print("Campos personalizados a crear en los equipos:\n  " + "\n  ".join(missing))
            if not args.apply:
                print("\nSimulación: repite con --apply para crearlos.")
                return 0
            create_custom_fields(nb, missing)
            print("Creados.")
            return 0

        rows = read_netkit_inventory(args.inventory)
        if not rows:
            print("El inventario no tiene equipos con estado OK.")
            return 1
        if missing:
            print("Aviso: faltan campos personalizados (" + ", ".join(missing) + "); solo se actualizará el "
                  "número de serie. Ejecuta antes: python3 netbox_sync.py preparar --apply")
        plan = import_inventory(nb, rows, site=args.site, role=args.role, create=args.create, apply=args.apply,
                                backups=last_backups(args.backups), inv_date=inventory_date(args.inventory),
                                has_cf=not missing)
        print("\n".join(plan.lines))
        c = plan.counts
        print(f"\n{c['crear']} a crear · {c['actualizar']} a actualizar · {c['igual']} sin cambios · {c['omitir']} omitidos")
        if not args.apply and (c["crear"] or c["actualizar"]):
            print("Simulación: no se ha tocado NetBox. Repite con --apply para aplicar.")
        elif c["crear"] or c["actualizar"]:
            print("Aplicado en NetBox.")
        else:
            print("Nada que cambiar en NetBox.")
        return 0
    except NetBoxError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    except (FileNotFoundError, KeyboardInterrupt) as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
