#!/usr/bin/env python3
# NetKit · Copyright (c) 2026 Luis Miguel de Frutos Herrero · Licencia MIT (ver LICENSE)
# SPDX-License-Identifier: MIT
"""backup_configs.py — Copia de seguridad multivendor de configuraciones de red.

Se conecta por SSH (Netmiko) a cada equipo del inventario, descarga la configuración,
la guarda con fecha, detecta cambios respecto a la copia anterior y deja un informe.

    pip install netmiko
    export NETKIT_USER=admin            # o se pide por teclado
    python3 backup_configs.py -i inventory.csv -o backups --workers 10 --git

Inventario CSV (sin contraseñas): name,host,device_type[,port][,command][,group]
"""
from __future__ import annotations

import argparse
import csv
import difflib
import getpass
import logging
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# Comando para obtener la configuración según el device_type de Netmiko
COMMANDS = {
    "cisco_ios": "show running-config",
    "cisco_xe": "show running-config",
    "cisco_nxos": "show running-config",
    "cisco_asa": "show running-config",
    "extreme_exos": "show configuration",
    "huawei": "display current-configuration",
    "huawei_vrp": "display current-configuration",
    "hp_procurve": "show running-config",
    "hp_comware": "display current-configuration",
    "aruba_os": "show running-config",
    "aruba_aoscx": "show running-config",
    "juniper_junos": "show configuration | display set",
    "fortinet": "show",
    "paloalto_panos": "show config running",
    "mikrotik_routeros": "/export terse",   # RouterOS 7 omite las claves; 6 las incluye
}

# Líneas que cambian solas (marcas de tiempo, contadores) y no deben contar como cambio
VOLATILE = [
    re.compile(p) for p in (
        r"^! Last configuration change at",
        r"^! NVRAM config last updated at",
        r"^!Time:",
        r"^Building configuration",
        r"^Current configuration : \d+ bytes",
        r"^ntp clock-period",
        r"^\s*!Software Version",
        r"^\s*#\s*Time:",
        r"^!\s*$",
        r"^# \S+ \S+ by RouterOS",          # MikroTik: "# 2026-11-23 10:00:00 by RouterOS 7.16.2"
        r"^# software id = ",
    )
]

log = logging.getLogger("backup")


@dataclass
class Device:
    name: str
    host: str
    device_type: str
    port: int = 22
    command: str = ""
    group: str = ""


@dataclass
class Result:
    device: Device
    ok: bool
    changed: bool = False
    path: str = ""
    error: str = ""
    seconds: float = 0.0
    diff_lines: int = 0


def load_inventory(path: str, group: str | None = None) -> list[Device]:
    devices = []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(line for line in f if not line.lstrip().startswith("#")):
            if not row.get("name") or not row.get("host"):
                continue
            d = Device(
                name=row["name"].strip(),
                host=row["host"].strip(),
                device_type=row.get("device_type", "cisco_ios").strip(),
                port=int(row.get("port") or 22),
                command=(row.get("command") or "").strip(),
                group=(row.get("group") or "").strip(),
            )
            if group and d.group != group:
                continue
            if not d.command and d.device_type not in COMMANDS:
                raise ValueError(f"{d.name}: device_type '{d.device_type}' sin comando conocido; indica la columna 'command'")
            devices.append(d)
    return devices


def normalize(config: str) -> str:
    """Quita líneas volátiles y espacios finales para comparar versiones."""
    out = []
    for line in config.replace("\r\n", "\n").split("\n"):
        line = line.rstrip()
        if any(p.search(line) for p in VOLATILE):
            continue
        out.append(line)
    return "\n".join(out).strip() + "\n"


def safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


def previous_backup(outdir: Path, name: str, today_dir: Path) -> Path | None:
    """La copia más reciente del equipo: la de hoy si ya se hizo (se compara antes de sobrescribirla),
    o si no la del último día anterior."""
    today = today_dir / f"{safe_name(name)}.cfg"
    if today.exists():
        return today
    candidates = sorted(p for p in outdir.glob(f"*/{safe_name(name)}.cfg") if p.parent != today_dir)
    return candidates[-1] if candidates else None


def fetch_config(dev: Device, username: str, password: str, secret: str, timeout: int) -> str:
    from netmiko import ConnectHandler  # import tardío: el resto del script funciona sin netmiko

    params = dict(device_type=dev.device_type, host=dev.host, port=dev.port, username=username,
                  password=password, secret=secret or password, conn_timeout=timeout,
                  read_timeout_override=max(timeout, 60), fast_cli=False)
    with ConnectHandler(**params) as conn:
        if secret and dev.device_type.startswith("cisco"):
            try:
                conn.enable()
            except Exception:  # noqa: BLE001  (equipos que ya entran en modo privilegiado)
                pass
        return conn.send_command(dev.command or COMMANDS[dev.device_type], read_timeout=120,
                                 **cmd_kwargs(dev.device_type))


def backup_one(dev: Device, creds: tuple[str, str, str], outdir: Path, today_dir: Path, timeout: int) -> Result:
    t0 = time.monotonic()
    try:
        raw = fetch_config(dev, *creds, timeout=timeout)
        if len(raw.strip()) < 50:
            raise RuntimeError("configuración vacía o demasiado corta (¿permisos insuficientes?)")
        prev = previous_backup(outdir, dev.name, today_dir)
        old_text = prev.read_text(encoding="utf-8") if prev else None     # se lee antes de sobrescribir la de hoy
        path = today_dir / f"{safe_name(dev.name)}.cfg"
        path.write_text(raw.replace("\r\n", "\n"), encoding="utf-8")   # se guarda tal cual
        config = normalize(raw)                                          # se compara sin lo volátil

        changed, n = False, 0
        if old_text is not None:
            old = normalize(old_text)
            if old != config:
                diff = list(difflib.unified_diff(old.splitlines(), config.splitlines(),
                                                 fromfile=f"{prev} (anterior)", tofile=str(path), lineterm=""))
                (today_dir / f"{safe_name(dev.name)}.diff").write_text("\n".join(diff) + "\n", encoding="utf-8")
                changed, n = True, sum(1 for l in diff if l[:1] in "+-" and not l.startswith(("+++", "---")))
        return Result(dev, True, changed, str(path), seconds=time.monotonic() - t0, diff_lines=n)
    except Exception as e:  # noqa: BLE001
        msg = error_text(e)
        return Result(dev, False, error=msg, seconds=time.monotonic() - t0)


def git_commit(outdir: Path, message: str) -> None:
    if not (outdir / ".git").exists():
        subprocess.run(["git", "init", "-q"], cwd=outdir, check=True)
    subprocess.run(["git", "add", "-A"], cwd=outdir, check=True)
    # Si el usuario no tiene identidad de git configurada, se usa una genérica para no fallar
    has_id = subprocess.run(["git", "config", "user.email"], cwd=outdir, capture_output=True).returncode == 0
    ident = [] if has_id else ["-c", "user.name=netkit", "-c", "user.email=netkit@localhost"]
    r = subprocess.run(["git", *ident, "commit", "-q", "-m", message], cwd=outdir)
    if r.returncode not in (0, 1):  # 1 = nada que confirmar
        log.warning("git commit devolvió %s", r.returncode)


def write_report(results: list[Result], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["name", "host", "device_type", "status", "changed", "diff_lines", "seconds", "file", "error"])
        for r in sorted(results, key=lambda r: (r.ok, r.device.name)):
            w.writerow([r.device.name, r.device.host, r.device.device_type, "OK" if r.ok else "ERROR",
                        "sí" if r.changed else "", r.diff_lines or "", f"{r.seconds:.1f}", r.path, r.error])


class _QuietLibs(logging.Filter):
    """Descarta los mensajes de Paramiko/Netmiko (conexión, banner...) salvo errores graves."""
    def filter(self, record: logging.LogRecord) -> bool:
        return not record.name.startswith(("paramiko", "netmiko")) or record.levelno >= logging.CRITICAL


def setup_logging() -> None:
    """Log de NetKit en pantalla; Paramiko (la librería SSH) solo si es grave, sin trazas internas."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for noisy in ("paramiko", "paramiko.transport", "netmiko"):
        logging.getLogger(noisy).setLevel(logging.CRITICAL)
    for h in logging.getLogger().handlers:          # el filtro en el handler vale aunque la librería
        if not any(isinstance(f, _QuietLibs) for f in h.filters):   # cambie su propio nivel
            h.addFilter(_QuietLibs())


# Prompt de EXOS: "* exos1.12 # ". Netmiko espera por defecto solo el nombre ("exos1"), que también
# aparece en la configuración (configure snmp sysName "exos1") y cortaba la salida a medias.
EXOS_PROMPT = r"(?m)^\*?\s?[\w.-]+\.\d+ #\s*$"


def cmd_kwargs(device_type: str) -> dict:
    """Parámetros extra de send_command según el fabricante."""
    return {"expect_string": EXOS_PROMPT} if device_type.startswith("extreme_exos") else {}


def error_text(e: Exception) -> str:
    """Primera línea con contenido del error (algunas excepciones empiezan por un salto de línea)."""
    lines = [l.strip() for l in str(e).splitlines() if l.strip()]
    msg = lines[0][:200] if lines else type(e).__name__
    if "no acceptable host key" in msg or "Incompatible ssh peer" in msg:
        msg += " (equipo con algoritmos SSH antiguos: ver 'Equipos antiguos' en el README)"
    return msg


class Credentials:
    """Credenciales por grupo del inventario, con las generales como respaldo.

    Generales:      NETKIT_USER, NETKIT_PASS, NETKIT_SECRET
    De un grupo:    NETKIT_USER_<GRUPO>, NETKIT_PASS_<GRUPO>, NETKIT_SECRET_<GRUPO>
                    (<GRUPO> en mayúsculas, con '-' y otros símbolos como '_': lab-cisco → LAB_CISCO)
    Lo que falte se pide por teclado una sola vez, antes de conectar.
    """

    def __init__(self, ask_secret: bool = False, env: dict | None = None):
        self.ask_secret = ask_secret
        self.env = os.environ if env is None else env
        self.cache: dict[str, tuple[str, str, str]] = {}

    @staticmethod
    def group_key(group: str) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "_", group or "").strip("_").upper()

    def _resolve(self, g: str) -> tuple[str, str, str]:
        if g in self.cache:
            return self.cache[g]
        sfx = f"_{g}" if g else ""
        user = self.env.get(f"NETKIT_USER{sfx}")
        if g and not user:                       # el grupo no tiene credenciales propias: las generales
            creds = self._resolve("")
        else:
            label = f" (grupo {g})" if g else ""
            user = user or input(f"Usuario{label}: ")
            password = self.env.get(f"NETKIT_PASS{sfx}") or getpass.getpass(f"Contraseña{label}: ")
            secret = self.env.get(f"NETKIT_SECRET{sfx}", "")
            if self.ask_secret and not secret:
                secret = getpass.getpass(f"Enable secret{label} (Intro = igual que la contraseña): ") or password
            creds = (user, password, secret)
        self.cache[g] = creds
        return creds

    def prepare(self, devices: list["Device"]) -> "Credentials":
        """Resuelve (y pide si hace falta) las credenciales de todos los grupos antes de lanzar hilos."""
        groups = list(dict.fromkeys(self.group_key(d.group) for d in devices))  # orden del inventario
        sin = [g for g in groups if g and not self.env.get(f"NETKIT_USER_{g}")]
        if len(sin) > 1 and not self.env.get("NETKIT_USER"):
            print(f"Aviso: los grupos {', '.join(sin)} no tienen credenciales propias y usarán las que "
                  f"escribas ahora.\n  Si son distintas, define NETKIT_USER_<GRUPO> y NETKIT_PASS_<GRUPO> "
                  f"(p. ej. NETKIT_USER_{sin[0]}).", file=sys.stderr)
        for g in groups:
            self._resolve(g)
        return self

    def for_device(self, dev: "Device") -> tuple[str, str, str]:
        return self._resolve(self.group_key(dev.group))


def get_credentials(args, devices: list | None = None) -> Credentials:
    return Credentials(getattr(args, "ask_secret", False)).prepare(devices or [Device("", "", "")])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Copia de seguridad multivendor de configuraciones (Netmiko).")
    ap.add_argument("-i", "--inventory", default="inventory.csv")
    ap.add_argument("-o", "--outdir", default="backups")
    ap.add_argument("-g", "--group", help="solo los equipos de este grupo")
    ap.add_argument("-w", "--workers", type=int, default=8, help="conexiones en paralelo (por defecto 8)")
    ap.add_argument("-t", "--timeout", type=int, default=20)
    ap.add_argument("--git", action="store_true", help="versionar la carpeta de backups con git")
    ap.add_argument("--ask-secret", action="store_true", help="pedir enable secret (Cisco)")
    ap.add_argument("--dry-run", action="store_true", help="solo valida el inventario")
    args = ap.parse_args(argv)
    setup_logging()

    devices = load_inventory(args.inventory, args.group)
    log.info("%d equipos en el inventario", len(devices))
    if args.dry_run:
        for d in devices:
            print(f"{d.name:30} {d.host:20} {d.device_type:15} {d.command or COMMANDS[d.device_type]}")
        return 0

    creds = get_credentials(args, devices)
    outdir = Path(args.outdir)
    today_dir = outdir / datetime.now().strftime("%Y-%m-%d")
    today_dir.mkdir(parents=True, exist_ok=True)

    results: list[Result] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(backup_one, d, creds.for_device(d), outdir, today_dir, args.timeout) for d in devices]
        for fut in as_completed(futures):
            r = fut.result()
            results.append(r)
            state = ("CAMBIO" if r.changed else "ok") if r.ok else f"ERROR: {r.error}"
            log.info("%-30s %s", r.device.name, state)

    write_report(results, today_dir / "_informe.csv")
    ok = sum(r.ok for r in results)
    changed = [r.device.name for r in results if r.changed]
    print(f"\nCorrectos: {ok}/{len(results)} · Con cambios: {len(changed)} · Informe: {today_dir / '_informe.csv'}")
    if changed:
        print("Cambios en: " + ", ".join(sorted(changed)))
    if args.git:
        git_commit(outdir, f"Backup {today_dir.name}: {ok}/{len(results)} OK, {len(changed)} con cambios")
    return 0 if ok == len(results) else 2


if __name__ == "__main__":
    sys.exit(main())
