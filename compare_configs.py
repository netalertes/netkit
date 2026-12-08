#!/usr/bin/env python3
# NetKit · Copyright (c) 2026 Luis Miguel de Frutos Herrero · Licencia MIT (ver LICENSE)
# SPDX-License-Identifier: MIT
"""compare_configs.py — Comparador de configuraciones de red.

Tres modos:
  1. Dos ficheros:                 compare_configs.py antes.cfg despues.cfg
  2. Un equipo entre dos fechas:   compare_configs.py --device sw1 --backups backups [--from 2026-11-01 --to 2026-11-21]
  3. Consistencia contra una referencia (equipos que deberían ser iguales):
                                   compare_configs.py --reference plantilla.cfg backups/2026-11-21/acc-*.cfg

Ignora las líneas que cambian solas (marcas de tiempo) y, en el modo 3, las que son propias de cada
equipo (hostname, IP, descripciones…). Añade las tuyas con --ignore 'regex'.
Con --html informe.html genera un informe lado a lado para revisar o adjuntar a un cambio.
Sale con código 1 si hay diferencias.
"""
from __future__ import annotations

import argparse
import difflib
import html
import re
import sys
from datetime import datetime
from pathlib import Path

from backup_configs import normalize, safe_name

# En consistencia, lo que es normal que difiera entre equipos iguales
DEFAULT_IGNORE = [
    r"^hostname ", r"^\s*sysname ", r'^configure snmp sysName', r"^\s*description ", r"^\s*ip address ",
    r"^\s*ipv4 address ", r"^\s*ipv6 address ", r"^snmp-server location", r"^snmp-server contact",
    r"^\s*snmp-agent sys-info (location|contact)", r"^configure snmp sysLocation", r"^configure snmp sysContact",
    r"^configure ports \S+ display-string", r"^\s*ip default-gateway ", r"^\s*interface (Vlan|Vlanif|vlan)\d+",
    r"^\s*alias ", r"^banner ", r"^end$", r"^return$",
]


def clean(text: str, ignore: list[re.Pattern]) -> list[str]:
    return [l for l in normalize(text).splitlines() if l.strip() and not any(p.search(l) for p in ignore)]


def diff_lines(a: list[str], b: list[str], name_a: str, name_b: str) -> list[str]:
    return list(difflib.unified_diff(a, b, name_a, name_b, lineterm="", n=2))


def changed(diff: list[str]) -> tuple[int, int]:
    plus = sum(1 for l in diff if l.startswith("+") and not l.startswith("+++"))
    minus = sum(1 for l in diff if l.startswith("-") and not l.startswith("---"))
    return plus, minus


def find_backups(root: Path, device: str) -> list[Path]:
    """Copias de un equipo en backups/<AAAA-MM-DD>/<equipo>.cfg, de la más antigua a la más reciente."""
    return sorted(p for p in root.glob(f"*/{safe_name(device)}.cfg") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.parent.name))


def pick_dates(files: list[Path], date_from: str | None, date_to: str | None) -> tuple[Path, Path]:
    if len(files) < 2:
        raise SystemExit("Hacen falta al menos dos copias de ese equipo para comparar.")
    by_date = {p.parent.name: p for p in files}
    if date_from and date_from not in by_date:
        raise SystemExit(f"No hay copia del {date_from}. Disponibles: {', '.join(by_date)}")
    if date_to and date_to not in by_date:
        raise SystemExit(f"No hay copia del {date_to}. Disponibles: {', '.join(by_date)}")
    b = by_date[date_to] if date_to else files[-1]
    a = by_date[date_from] if date_from else [p for p in files if p != b][-1]
    return a, b


def html_report(pairs: list[tuple[str, str, list[str], list[str]]], title: str) -> str:
    """pairs: (nombre_a, nombre_b, líneas_a, líneas_b)."""
    hd = difflib.HtmlDiff(tabsize=2, wrapcolumn=90)
    rows, sections = [], []
    for i, (na, nb, a, b) in enumerate(pairs):
        plus, minus = changed(diff_lines(a, b, na, nb))
        state = "Igual" if not (plus or minus) else f"+{plus} / -{minus}"
        cls = "ok" if not (plus or minus) else "diff"
        rows.append(f'<tr class="{cls}"><td><a href="#d{i}">{html.escape(nb)}</a></td>'
                    f'<td>{html.escape(na)}</td><td>{state}</td></tr>')
        if plus or minus:
            table = hd.make_table(a, b, html.escape(na), html.escape(nb), context=True, numlines=2)
            sections.append(f'<h2 id="d{i}">{html.escape(nb)}</h2>{table}')
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>
body{{font-family:system-ui,-apple-system,Segoe UI,sans-serif;margin:24px;color:#0f172a}}
h1{{font-size:22px}} h2{{font-size:16px;margin-top:32px}}
table.summary{{border-collapse:collapse;margin:16px 0}} .summary td,.summary th{{border:1px solid #cbd5e1;padding:6px 10px;text-align:left}}
tr.ok td:last-child{{color:#15803d}} tr.diff td:last-child{{color:#b45309;font-weight:600}}
table.diff{{font-family:ui-monospace,Consolas,monospace;font-size:12px;border:1px solid #cbd5e1}}
.diff_header{{background:#f1f5f9}} td.diff_header{{text-align:right}} .diff_next{{background:#f8fafc}}
.diff_add{{background:#dcfce7}} .diff_chg{{background:#fef3c7}} .diff_sub{{background:#fee2e2}}
</style></head><body>
<h1>{html.escape(title)}</h1><p>Generado el {datetime.now():%d/%m/%Y %H:%M} con NetKit.</p>
<table class="summary"><tr><th>Equipo / fichero</th><th>Comparado con</th><th>Resultado</th></tr>{''.join(rows)}</table>
{''.join(sections) or '<p>Sin diferencias.</p>'}
</body></html>"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compara configuraciones: dos ficheros, un equipo entre fechas o consistencia contra una referencia.")
    ap.add_argument("files", nargs="*", help="ficheros a comparar")
    ap.add_argument("--device", help="nombre del equipo (modo fechas)")
    ap.add_argument("--backups", default="backups", help="carpeta de copias de backup_configs.py")
    ap.add_argument("--from", dest="date_from", help="fecha inicial AAAA-MM-DD (por defecto, la penúltima copia)")
    ap.add_argument("--to", dest="date_to", help="fecha final AAAA-MM-DD (por defecto, la última copia)")
    ap.add_argument("--reference", help="configuración de referencia (modo consistencia)")
    ap.add_argument("--ignore", action="append", default=[], help="regex de líneas a ignorar (se puede repetir)")
    ap.add_argument("--no-default-ignore", action="store_true", help="en consistencia, no ignorar hostname/IP/descripciones")
    ap.add_argument("--html", help="guardar informe HTML en este fichero")
    args = ap.parse_args(argv)

    user_ignore = [re.compile(p) for p in args.ignore]
    pairs: list[tuple[str, str, list[str], list[str]]] = []

    if args.reference:
        if not args.files:
            ap.error("indica los ficheros a comparar con la referencia")
        ignore = user_ignore + ([] if args.no_default_ignore else [re.compile(p) for p in DEFAULT_IGNORE])
        ref = clean(Path(args.reference).read_text(encoding="utf-8", errors="replace"), ignore)
        for f in args.files:
            pairs.append((args.reference, f, ref, clean(Path(f).read_text(encoding="utf-8", errors="replace"), ignore)))
        title = f"Consistencia contra {Path(args.reference).name}"
    elif args.device:
        a, b = pick_dates(find_backups(Path(args.backups), args.device), args.date_from, args.date_to)
        pairs.append((str(a), str(b), clean(a.read_text(encoding="utf-8"), user_ignore),
                      clean(b.read_text(encoding="utf-8"), user_ignore)))
        title = f"Cambios en {args.device}: {a.parent.name} → {b.parent.name}"
    elif len(args.files) == 2:
        a, b = map(Path, args.files)
        pairs.append((str(a), str(b), clean(a.read_text(encoding="utf-8", errors="replace"), user_ignore),
                      clean(b.read_text(encoding="utf-8", errors="replace"), user_ignore)))
        title = f"{a.name} → {b.name}"
    else:
        ap.error("usa dos ficheros, --device o --reference")

    differences = 0
    for na, nb, a, b in pairs:
        d = diff_lines(a, b, na, nb)
        plus, minus = changed(d)
        if plus or minus:
            differences += 1
            print("\n".join(d))
        print(f"## {nb}: {'igual' if not (plus or minus) else f'+{plus} / -{minus} líneas'}\n")
    if args.html:
        Path(args.html).write_text(html_report(pairs, title), encoding="utf-8")
        print(f"Informe HTML: {args.html}")
    print(f"{len(pairs)} comparación(es), {differences} con diferencias.")
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main())
