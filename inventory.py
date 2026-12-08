#!/usr/bin/env python3
# NetKit · Copyright (c) 2026 Luis Miguel de Frutos Herrero · Licencia MIT (ver LICENSE)
# SPDX-License-Identifier: MIT
"""inventory.py — Inventario multivendor de modelos, versiones y números de serie.

Se conecta por SSH (Netmiko) a cada equipo del inventario, ejecuta los comandos de versión
y genera:
  · inventario.csv / inventario.json   – equipo, modelo, versión, nº de serie, uptime
  · resumen de versiones               – cuántos equipos hay en cada versión (útil para planificar upgrades)
  · netalert_importar.txt              – plataformas y versiones listas para pegar en @NetAlertES_bot (/importar)

    pip install netmiko
    python3 inventory.py -i inventory.csv -o inventario --workers 10
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from backup_configs import Device, error_text, get_credentials, load_inventory, setup_logging, cmd_kwargs

log = logging.getLogger("inventory")

# Comandos por device_type (Netmiko). La salida de todos se concatena y se analiza junta.
VERSION_COMMANDS = {
    "cisco_ios": ["show version"],
    "cisco_xe": ["show version"],
    "cisco_nxos": ["show version"],
    "cisco_asa": ["show version"],
    "extreme_exos": ["show version", "show switch"],
    "huawei": ["display version", "display esn"],
    "huawei_vrp": ["display version", "display esn"],
    "hp_procurve": ["show system"],
    "hp_comware": ["display version", "display device manuinfo"],
    "aruba_os": ["show version", "show inventory"],
    "aruba_aoscx": ["show version", "show system"],
    "juniper_junos": ["show version", "show chassis hardware | match Chassis"],
    "fortinet": ["get system status"],
    "paloalto_panos": ["show system info"],
    "mikrotik_routeros": ["/system identity print", "/system resource print", "/system routerboard print"],
}


def _m(pattern: str, text: str, group: int = 1, flags: int = re.M) -> str:
    m = re.search(pattern, text, flags)
    return m.group(group).strip() if m else ""


# ---------------------------------------------------------------- analizadores por fabricante
def parse_cisco_ios(t: str) -> dict:
    version = _m(r"Cisco IOS XE Software, Version (\S+)", t) or _m(r"Version ([^,\s]+)", t)
    major = re.match(r"(\d+)\.", version)
    # IOS XE: lo dice el texto o lo delata la versión (16.x y posteriores; el IOS clásico va por 12.x/15.x).
    # Así se reconocen también equipos e imágenes (IOL, por ejemplo) cuyo 'show version' no menciona "IOS XE".
    xe = bool(re.search(r"IOS[ -]?XE", t)) or bool(major and int(major.group(1)) >= 16)
    return {
        "hostname": _m(r"^(\S+) uptime is", t),
        "model": _m(r"^Model [Nn]umber\s*:\s*(\S+)", t) or _m(r"^cisco (\S+) \(.*\) processor", t)
                 or ("IOL" if re.search(r"Linux Software|X86_64_LINUX|IOU|IOL", t) else ""),
        "version": version,
        "serial": _m(r"^System [Ss]erial [Nn]umber\s*:\s*(\S+)", t) or _m(r"Processor board ID (\S+)", t),
        "uptime": _m(r"uptime is (.+)$", t),
        "product": "cisco_iosxe" if xe else "cisco_ios",
    }


def parse_cisco_nxos(t: str) -> dict:
    return {
        "hostname": _m(r"Device name:\s*(\S+)", t),
        "model": _m(r"cisco (Nexus\s?\S*\s+\S+)\s+[Cc]hassis", t),
        "version": _m(r"NXOS: version (\S+)", t) or _m(r"system:\s+version (\S+)", t),
        "serial": _m(r"Processor [Bb]oard ID (\S+)", t),
        "uptime": _m(r"Kernel uptime is (.+)$", t),
        "product": "cisco_nxos",
    }


def parse_cisco_asa(t: str) -> dict:
    return {
        "hostname": _m(r"^(\S+) up \d", t),
        "model": _m(r"^Hardware:\s+([^,]+)", t),
        "version": _m(r"Adaptive Security Appliance Software Version (\S+)", t),
        "serial": _m(r"^Serial Number:\s*(\S+)", t),
        "uptime": _m(r"^\S+ up (.+)$", t),
        "product": "cisco_asa",
    }


def parse_exos(t: str) -> dict:
    return {
        "hostname": _m(r"^SysName:\s*(\S+)", t),
        "model": _m(r"^System Type:\s*(\S+)", t),
        "version": _m(r"(?:ExtremeXOS|Switch Engine) version (\S+)", t) or _m(r"IMG:\s*(\S+)", t),
        "serial": _m(r"^(?:Switch|Slot-1)\s*:\s*\S+\s+(\S+)", t),
        "uptime": _m(r"^System UpTime:\s*(.+)$", t),
        "product": "extreme_exos",
    }


def parse_huawei(t: str) -> dict:
    return {
        "hostname": "",
        "model": _m(r"^HUAWEI (\S+).*uptime is", t) or _m(r"Version [\d.]+ \((\S+) V", t),
        "version": _m(r"Version [\d.]+ \(\S+ (V\w+)\)", t),
        "serial": _m(r"ESN of (?:slot|device)[^:]*:\s*(\S+)", t),
        "uptime": _m(r"uptime is (.+)$", t),
        "product": "huawei_vrp",
    }


def parse_procurve(t: str) -> dict:
    return {
        "hostname": _m(r"System Name\s*:\s*(\S+)", t),
        "model": _m(r"^\s*Product Name\s*:\s*(.+)$", t),
        "version": _m(r"Software revision\s*:\s*(\S+)", t),
        "serial": _m(r"Serial Number\s*:\s*(\S+)", t),
        "uptime": _m(r"Up Time\s*:\s*(.+?)(?:\s{2,}|$)", t),
        "product": "hpe_aosswitch",
    }


def parse_comware(t: str) -> dict:
    return {
        "hostname": "",
        "model": _m(r"^(?:HPE|H3C) (.+?) uptime is", t),
        "version": _m(r"Comware Software, Version (\S+?),", t),
        "serial": _m(r"DEVICE_SERIAL_NUMBER\s*:\s*(\S+)", t),
        "uptime": _m(r"uptime is (.+)$", t),
        "product": "hpe_comware",
    }


def parse_aruba_os(t: str) -> dict:
    return {
        "hostname": "",
        "model": _m(r"ArubaOS \(MODEL: ([^)]+)\)", t),
        "version": _m(r"ArubaOS \(MODEL: [^)]+\), Version (\S+)", t),
        "serial": _m(r"System Serial#\s*:\s*(\S+)", t),
        "uptime": _m(r"Switch uptime is (.+)$", t),
        "product": "aruba_aos8",
    }


def parse_aoscx(t: str) -> dict:
    ver = _m(r"^Version\s*:\s*(\S+)", t)
    return {
        "hostname": _m(r"^Hostname\s*:\s*(\S+)", t),
        "model": _m(r"^Product Name\s*:\s*(.+)$", t),
        "version": re.sub(r"^[A-Z]{2}\.", "", ver),          # FL.10.13.1010 → 10.13.1010
        "serial": _m(r"^Chassis Serial Nbr\s*:\s*(\S+)", t),
        "uptime": _m(r"^Up Time\s*:\s*(.+)$", t),
        "product": "aruba_aoscx",
    }


def parse_junos(t: str) -> dict:
    ver = _m(r"^Junos:\s*(\S+)", t) or _m(r"JUNOS .*\[(\S+)\]", t)
    return {
        "hostname": _m(r"^Hostname:\s*(\S+)", t),
        "model": _m(r"^Model:\s*(\S+)", t),
        "version": ver,
        "serial": _m(r"^Chassis\s+(\S+)", t),
        "uptime": "",
        "product": "juniper_evo" if "EVO" in ver.upper() else "juniper_junos",
    }


def parse_fortinet(t: str) -> dict:
    return {
        "hostname": _m(r"^Hostname:\s*(\S+)", t),
        "model": _m(r"^Version:\s*(\S+) v", t),
        "version": _m(r"^Version:\s*\S+ v([\d.]+)", t),
        "serial": _m(r"^Serial-Number:\s*(\S+)", t),
        "uptime": "",
        "product": "fortinet_fortios",
    }


def parse_panos(t: str) -> dict:
    return {
        "hostname": _m(r"^hostname:\s*(\S+)", t),
        "model": _m(r"^model:\s*(\S+)", t),
        "version": _m(r"^sw-version:\s*(\S+)", t),
        "serial": _m(r"^serial:\s*(\S+)", t),
        "uptime": _m(r"^uptime:\s*(.+)$", t),
        "product": "paloalto_panos",
    }


def parse_mikrotik(t: str) -> dict:
    return {
        "hostname": _m(r"^\s*name:\s*(\S+)", t),
        "model": _m(r"^\s*board-name:\s*(.+)$", t) or _m(r"^\s*model:\s*(.+)$", t),
        "version": _m(r"^\s*version:\s*([\d.]+\w*)", t),
        "serial": _m(r"^\s*serial-number:\s*(\S+)", t),
        "uptime": _m(r"^\s*uptime:\s*(\S+)", t),
        "product": "mikrotik_routeros",
    }


PARSERS = {
    "cisco_ios": parse_cisco_ios, "cisco_xe": parse_cisco_ios, "cisco_nxos": parse_cisco_nxos,
    "cisco_asa": parse_cisco_asa, "extreme_exos": parse_exos, "huawei": parse_huawei, "huawei_vrp": parse_huawei,
    "hp_procurve": parse_procurve, "hp_comware": parse_comware, "aruba_os": parse_aruba_os,
    "aruba_aoscx": parse_aoscx, "juniper_junos": parse_junos, "fortinet": parse_fortinet,
    "paloalto_panos": parse_panos, "mikrotik_routeros": parse_mikrotik,
}

FIELDS = ["name", "host", "device_type", "hostname", "model", "version", "serial", "uptime",
          "netalert_product", "status", "error"]


def parse_output(device_type: str, text: str) -> dict:
    parser = PARSERS.get(device_type)
    if not parser:
        return {"hostname": "", "model": "", "version": "", "serial": "", "uptime": "", "product": ""}
    return parser(text)


# ---------------------------------------------------------------- recogida
def collect_one(dev: Device, creds: tuple[str, str, str], timeout: int) -> dict:
    from netmiko import ConnectHandler

    row = {"name": dev.name, "host": dev.host, "device_type": dev.device_type}
    cmds = VERSION_COMMANDS.get(dev.device_type)
    if not cmds:
        return {**row, "status": "OMITIDO", "error": f"device_type '{dev.device_type}' sin comandos de versión"}
    try:
        user, password, secret = creds
        with ConnectHandler(device_type=dev.device_type, host=dev.host, port=dev.port, username=user,
                            password=password, secret=secret or password, conn_timeout=timeout,
                            fast_cli=False) as conn:
            text = "\n".join(conn.send_command(c, read_timeout=60, **cmd_kwargs(dev.device_type)) for c in cmds)
        data = parse_output(dev.device_type, text)
        status = "OK" if data["version"] else "SIN VERSIÓN"
        return {**row, **{k: data[k] for k in ("hostname", "model", "version", "serial", "uptime")},
                "netalert_product": data["product"] if data["version"] else "", "status": status, "error": ""}
    except Exception as e:  # noqa: BLE001
        msg = error_text(e)
        return {**row, "status": "ERROR", "error": msg}


# ---------------------------------------------------------------- salidas
def write_outputs(rows: list[dict], outdir: Path) -> dict[str, Path]:
    outdir.mkdir(parents=True, exist_ok=True)
    rows = sorted(rows, key=lambda r: (r.get("netalert_product", ""), r.get("version", ""), r["name"]))
    paths = {"csv": outdir / "inventario.csv", "json": outdir / "inventario.json",
             "versions": outdir / "resumen_versiones.txt", "netalert": outdir / "netalert_importar.txt"}
    with open(paths["csv"], "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})
    paths["json"].write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")

    ok = [r for r in rows if r.get("status") == "OK"]
    plat = lambda r: r.get("netalert_product") or r["device_type"]   # plataforma real (IOS XE, no el driver)
    counts = Counter((plat(r), r["version"]) for r in ok)
    lines = [f"Resumen de versiones · {datetime.now():%Y-%m-%d %H:%M} · {len(ok)}/{len(rows)} equipos leídos", ""]
    for (dtype, ver), n in sorted(counts.items(), key=lambda x: (x[0][0], x[0][1])):
        models = sorted({r["model"] for r in ok if plat(r) == dtype and r["version"] == ver and r["model"]})
        lines.append(f"{dtype:15} {ver:28} {n:4} equipo(s)  {', '.join(models[:4])}")
    paths["versions"].write_text("\n".join(lines) + "\n", encoding="utf-8")

    pairs = sorted({(r["netalert_product"], r["version"]) for r in ok if r.get("netalert_product")})
    body = "\n".join(f"{p} {v}" for p, v in pairs)
    note = ("# Copia desde /importar hasta el final y envíalo a @NetAlertES_bot (gratis, máx. 25 combinaciones).\n"
            if len(pairs) <= 25 else
            f"# Hay {len(pairs)} combinaciones de plataforma y versión; el bot admite 25. Quita las menos críticas.\n")
    paths["netalert"].write_text(note + "/importar\n" + body + "\n", encoding="utf-8")
    return paths


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Inventario multivendor de modelos, versiones y números de serie.")
    ap.add_argument("-i", "--inventory", default="inventory.csv")
    ap.add_argument("-o", "--outdir", default=None, help="carpeta de salida (por defecto inventario/AAAA-MM-DD)")
    ap.add_argument("-g", "--group")
    ap.add_argument("-w", "--workers", type=int, default=8)
    ap.add_argument("-t", "--timeout", type=int, default=20)
    ap.add_argument("--ask-secret", action="store_true")
    args = ap.parse_args(argv)
    setup_logging()

    devices = load_inventory(args.inventory, args.group)
    creds = get_credentials(args, devices)
    outdir = Path(args.outdir or f"inventario/{datetime.now():%Y-%m-%d}")
    t0 = time.monotonic()
    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(collect_one, d, creds.for_device(d), args.timeout) for d in devices]
        for fut in as_completed(futures):
            r = fut.result()
            rows.append(r)
            log.info("%-30s %-10s %s %s", r["name"], r["status"], r.get("version", ""), r.get("error", ""))
    paths = write_outputs(rows, outdir)
    ok = sum(r["status"] == "OK" for r in rows)
    print(f"\nLeídos {ok}/{len(rows)} equipos en {time.monotonic() - t0:.0f} s")
    for label, p in paths.items():
        print(f"  {label:9} {p}")
    return 0 if ok == len(rows) else 2


if __name__ == "__main__":
    sys.exit(main())
