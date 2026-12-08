#!/usr/bin/env python3
# NetKit · Copyright (c) 2026 Luis Miguel de Frutos Herrero · Licencia MIT (ver LICENSE)
# SPDX-License-Identifier: MIT
"""mass_change.py — Cambios masivos de configuración, con red de seguridad.

Por defecto NO toca nada: muestra qué comandos se enviarían a cada equipo (simulación).
Con --apply, para cada equipo:
  1. guarda la configuración actual (copia previa)
  2. envía los comandos
  3. detecta errores en la respuesta del equipo (% Invalid input, Error:, ...)
  4. guarda la configuración en memoria si se pide (--save)
  5. guarda la configuración resultante y el diff antes/después
Ante el primer error se detiene (salvo --continue-on-error), para no propagar un fallo a toda la red.

    python3 mass_change.py -i inventory.csv -c cambio.txt -g acceso              # simulación
    python3 mass_change.py -i inventory.csv -c cambio.txt -g acceso --apply --save

Fichero de comandos: una línea por comando; '#' para comentarios. Para comandos distintos por
fabricante, usa secciones con el device_type de Netmiko:

    [cisco_ios]
    ntp server 10.0.0.1
    [extreme_exos]
    configure sntp-client primary 10.0.0.1 vr VR-Default
"""
from __future__ import annotations

import argparse
import csv
import difflib
import logging
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from backup_configs import (COMMANDS as SHOW_CONFIG, Device, error_text, get_credentials, load_inventory, normalize,
                            safe_name, setup_logging, cmd_kwargs)

log = logging.getLogger("mass_change")

# Respuestas del equipo que indican que un comando no se aplicó
ERROR_RE = re.compile(
    r"^\s*% ?(Invalid|Incomplete|Ambiguous|Unrecognized|Bad|Error)|Invalid input detected|^\s*Error:|"
    r"Unrecognized command|Incomplete command|Ambiguous command|syntax error|Unknown command|"
    r"Wrong parameter|Too many parameters|^\s*% .*not found", re.M | re.I)

CONFIRM_WORD = "APLICAR"

# Plataformas en las que los cambios no se aplican hasta hacer commit
COMMIT_TYPES = {"juniper", "juniper_junos", "cisco_xr", "paloalto_panos"}


@dataclass
class Plan:
    device: Device
    commands: list[str]


@dataclass
class Outcome:
    device: Device
    status: str                      # OK | ERROR | OMITIDO | NO EJECUTADO
    detail: str = ""
    diff_lines: int = 0
    files: list[str] = field(default_factory=list)
    seconds: float = 0.0


def parse_commands(text: str) -> dict[str, list[str]]:
    """{'*': [...comunes], 'cisco_ios': [...], ...}. Las líneas de antes de la primera sección son comunes."""
    sections: dict[str, list[str]] = {"*": []}
    current = "*"
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.fullmatch(r"\s*\[([\w*]+)\]\s*", line)
        if m:
            current = m.group(1)
            sections.setdefault(current, [])
            continue
        sections.setdefault(current, []).append(line)
    return sections


def build_plan(devices: list[Device], sections: dict[str, list[str]]) -> list[Plan]:
    plans = []
    for d in devices:
        cmds = sections.get(d.device_type) or sections.get("*") or []
        plans.append(Plan(d, list(cmds)))
    return plans


def find_errors(output: str) -> list[str]:
    return [l.strip() for l in output.splitlines() if ERROR_RE.search(l)][:5]


def apply_one(plan: Plan, creds: tuple[str, str, str], outdir: Path, save: bool, timeout: int) -> Outcome:
    from netmiko import ConnectHandler

    d, t0 = plan.device, time.monotonic()
    if not plan.commands:
        return Outcome(d, "OMITIDO", "sin comandos para este tipo de equipo")
    base = outdir / safe_name(d.name)
    show_cfg = d.command or SHOW_CONFIG.get(d.device_type, "show running-config")
    files = []
    try:
        user, password, secret = creds
        with ConnectHandler(device_type=d.device_type, host=d.host, port=d.port, username=user, password=password,
                            secret=secret or password, conn_timeout=timeout, fast_cli=False) as conn:
            if secret and d.device_type.startswith("cisco"):
                try:
                    conn.enable()
                except Exception:  # noqa: BLE001
                    pass
            before = conn.send_command(show_cfg, read_timeout=120, **cmd_kwargs(d.device_type))
            Path(f"{base}.antes.cfg").write_text(before, encoding="utf-8")
            files.append(f"{base}.antes.cfg")

            commit_based = d.device_type in COMMIT_TYPES
            output = conn.send_config_set(plan.commands, read_timeout=120, cmd_verify=False,
                                          exit_config_mode=not commit_based)
            errors = find_errors(output)
            if commit_based:
                if errors:  # no se confirma un candidato con errores: se descarta
                    try:
                        output += "\n" + conn.send_command_timing("rollback 0" if "juniper" in d.device_type else "abort")
                        conn.exit_config_mode()
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    try:
                        output += "\n" + conn.commit()
                        conn.exit_config_mode()
                    except Exception as e:  # noqa: BLE001
                        errors = [f"commit fallido: {error_text(e)}"]
            Path(f"{base}.salida.txt").write_text(output, encoding="utf-8")
            files.append(f"{base}.salida.txt")
            if errors:
                return Outcome(d, "ERROR", " | ".join(errors), files=files, seconds=time.monotonic() - t0)

            if save:
                try:
                    conn.save_config()
                except NotImplementedError:
                    log.warning("%s: Netmiko no sabe guardar en %s; guárdalo a mano", d.name, d.device_type)
            after = conn.send_command(show_cfg, read_timeout=120, **cmd_kwargs(d.device_type))
        Path(f"{base}.despues.cfg").write_text(after, encoding="utf-8")
        files.append(f"{base}.despues.cfg")
        diff = list(difflib.unified_diff(normalize(before).splitlines(), normalize(after).splitlines(),
                                         "antes", "despues", lineterm=""))
        Path(f"{base}.diff").write_text("\n".join(diff) + "\n", encoding="utf-8")
        files.append(f"{base}.diff")
        n = sum(1 for l in diff if l[:1] in "+-" and not l.startswith(("+++", "---")))
        detail = "" if n else "sin cambios en la configuración (¿ya estaba aplicado?)"
        return Outcome(d, "OK", detail, n, files, time.monotonic() - t0)
    except Exception as e:  # noqa: BLE001
        msg = error_text(e)
        return Outcome(d, "ERROR", msg, files=files, seconds=time.monotonic() - t0)


def print_plan(plans: list[Plan]) -> None:
    for p in plans:
        print(f"\n== {p.device.name} ({p.device.host}, {p.device.device_type})")
        if not p.commands:
            print("   (sin comandos para este tipo: se omitirá)")
        for c in p.commands:
            print(f"   {c}")


def confirm(n: int, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    print(f"\nVas a modificar la configuración de {n} equipo(s).")
    try:
        return input(f"Escribe {CONFIRM_WORD} para continuar: ").strip() == CONFIRM_WORD
    except EOFError:
        return False


def write_report(outcomes: list[Outcome], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["name", "host", "device_type", "status", "diff_lines", "seconds", "detail"])
        for o in outcomes:
            w.writerow([o.device.name, o.device.host, o.device.device_type, o.status, o.diff_lines or "",
                        f"{o.seconds:.1f}", o.detail])


def run(plans: list[Plan], creds, outdir: Path, save: bool, timeout: int, workers: int,
        stop_on_error: bool, applier=apply_one) -> list[Outcome]:
    """Ejecuta el plan. En serie (workers=1) se detiene en el primer error; en paralelo deja de lanzar nuevos.
    `creds` puede ser una tupla (usuario, contraseña, secret) o un objeto Credentials (por grupo)."""
    for_dev = creds.for_device if hasattr(creds, "for_device") else (lambda d: creds)
    outdir.mkdir(parents=True, exist_ok=True)
    outcomes: list[Outcome] = []
    stopped = False
    if workers <= 1:
        for p in plans:
            if stopped:
                outcomes.append(Outcome(p.device, "NO EJECUTADO", "detenido por un error anterior"))
                continue
            o = applier(p, for_dev(p.device), outdir, save, timeout)
            outcomes.append(o)
            log.info("%-30s %-12s %s", p.device.name, o.status, o.detail)
            stopped = stop_on_error and o.status == "ERROR"
        return outcomes
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = list(plans)
        running = {}
        while pending or running:
            while pending and len(running) < workers and not stopped:
                p = pending.pop(0)
                running[pool.submit(applier, p, for_dev(p.device), outdir, save, timeout)] = p
            if stopped:
                outcomes += [Outcome(p.device, "NO EJECUTADO", "detenido por un error anterior") for p in pending]
                pending = []
            if not running:
                break
            done = next(as_completed(running))
            running.pop(done)
            o = done.result()
            outcomes.append(o)
            log.info("%-30s %-12s %s", o.device.name, o.status, o.detail)
            stopped = stopped or (stop_on_error and o.status == "ERROR")
    return outcomes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Cambios masivos de configuración con simulación, copia previa y diff.")
    ap.add_argument("-i", "--inventory", default="inventory.csv")
    ap.add_argument("-c", "--commands", required=True, help="fichero con los comandos (admite secciones [device_type])")
    ap.add_argument("-g", "--group")
    ap.add_argument("-o", "--outdir", default=None, help="carpeta de resultados (por defecto cambios/AAAAMMDD-HHMMSS)")
    ap.add_argument("--apply", action="store_true", help="aplicar de verdad (sin esto, solo simulación)")
    ap.add_argument("--save", action="store_true", help="guardar la configuración en memoria tras aplicar")
    ap.add_argument("--yes", action="store_true", help=f"no pedir la confirmación '{CONFIRM_WORD}' (para scripts)")
    ap.add_argument("--continue-on-error", action="store_true", help="seguir con el resto aunque falle un equipo")
    ap.add_argument("-w", "--workers", type=int, default=1, help="equipos en paralelo (por defecto 1, en serie)")
    ap.add_argument("-t", "--timeout", type=int, default=20)
    ap.add_argument("--ask-secret", action="store_true")
    args = ap.parse_args(argv)
    setup_logging()

    devices = load_inventory(args.inventory, args.group)
    sections = parse_commands(Path(args.commands).read_text(encoding="utf-8"))
    plans = build_plan(devices, sections)
    print_plan(plans)
    active = [p for p in plans if p.commands]
    if not args.apply:
        print(f"\nSIMULACIÓN: {len(active)} equipo(s) recibirían cambios. No se ha tocado nada. Usa --apply para aplicarlo.")
        return 0
    if not active or not confirm(len(active), args.yes):
        print("Cancelado: no se ha aplicado nada.")
        return 1

    creds = get_credentials(args, [p.device for p in active])
    outdir = Path(args.outdir or f"cambios/{datetime.now():%Y%m%d-%H%M%S}")
    (outdir).mkdir(parents=True, exist_ok=True)
    (outdir / "comandos.txt").write_text(Path(args.commands).read_text(encoding="utf-8"), encoding="utf-8")
    outcomes = run(plans, creds, outdir, args.save, args.timeout, args.workers, not args.continue_on_error)
    write_report(outcomes, outdir / "_informe.csv")
    c = {s: sum(o.status == s for o in outcomes) for s in ("OK", "ERROR", "OMITIDO", "NO EJECUTADO")}
    print(f"\nOK: {c['OK']} · Errores: {c['ERROR']} · Omitidos: {c['OMITIDO']} · No ejecutados: {c['NO EJECUTADO']}")
    print(f"Copias previas, salidas y diffs en: {outdir}")
    if c["ERROR"]:
        print("Para volver atrás en un equipo, tienes su configuración previa en <equipo>.antes.cfg.")
    return 0 if not c["ERROR"] else 2


if __name__ == "__main__":
    sys.exit(main())
