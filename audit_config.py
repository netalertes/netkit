#!/usr/bin/env python3
# NetKit · Copyright (c) 2026 Luis Miguel de Frutos Herrero · Licencia MIT (ver LICENSE)
# SPDX-License-Identifier: MIT
"""audit_config.py — Auditoría rápida de buenas prácticas en configuraciones de red.

Analiza ficheros de configuración (sin conectarse a los equipos) de:
  · Cisco IOS / IOS-XE / NX-OS   · Huawei VRP   · Extreme EXOS   · HPE Aruba AOS-CX
y genera un informe de hallazgos por gravedad, con cómo corregir cada uno, en consola, HTML, Markdown o CSV.

    python3 audit_config.py backups/2026-11-21/*.cfg
    python3 audit_config.py backups/2026-11-21/ --format html -o auditoria.html
    python3 audit_config.py sw1.cfg --min-severity MEDIA

Sin dependencias: solo Python 3.9+. Sale con código 1 si hay hallazgos de gravedad ALTA.
"""
from __future__ import annotations

import argparse
import csv
import io
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

SEVERITIES = {"ALTA": 3, "MEDIA": 2, "BAJA": 1}


@dataclass
class Finding:
    severity: str
    check: str
    message: str
    items: list[str] = field(default_factory=list)


@dataclass
class Report:
    file: str
    vendor: str
    hostname: str
    findings: list[Finding]
    skipped: bool = False          # fabricante no soportado: no se audita ni cuenta como hallazgo

    @property
    def name(self) -> str:
        return self.hostname or Path(self.file).stem


VENDOR_NAMES = {"ios": "Cisco IOS / IOS XE", "nxos": "Cisco NX-OS", "huawei": "Huawei VRP",
                "exos": "Extreme EXOS", "aoscx": "Aruba AOS-CX"}

# Cómo corregir cada control. Los < > son valores tuyos. Revisa la sintaxis para tu versión antes de aplicarlo.
FIXES: dict[str, dict[str, str]] = {
    "ios": {
        "telnet": "line vty 0 15 → transport input ssh",
        "vty-acl": "ip access-list standard GESTION → permit <red-de-gestión>; line vty 0 15 → access-class GESTION in",
        "ssh-v2": "ip ssh version 2",
        "enable-password": "no enable password; enable algorithm-type scrypt secret <clave>",
        "user-password": "username <usuario> algorithm-type scrypt secret <clave>",
        "password-encryption": "service password-encryption",
        "http-server": "no ip http server (si necesitas la web: ip http secure-server)",
        "aaa": "aaa new-model + servidores TACACS+/RADIUS (planifícalo: cambia el inicio de sesión)",
        "banner": "banner login ^Acceso solo para personal autorizado^",
        "exec-timeout": "line vty 0 15 → exec-timeout 10 0",
        "source-route": "no ip source-route",
        "login-block": "login block-for 120 attempts 5 within 60",
        "snmp-default": "no snmp-server community <public|private> y crea una comunidad propia con ACL (o SNMPv3)",
        "snmp-rw": "no snmp-server community <comunidad> RW (usa RO o SNMPv3)",
        "snmp-acl": "snmp-server community <comunidad> RO <ACL>",
        "syslog": "logging host <IP-del-servidor-syslog>",
        "ntp": "ntp server <IP-del-servidor-NTP>",
        "stp-mode": "spanning-tree mode rapid-pvst",
        "trunk-allowed": "en cada troncal: switchport trunk allowed vlan <lista>",
        "bpduguard": "global: spanning-tree portfast edge bpduguard default (y portfast en los puertos de acceso)",
        "vlan1": "switchport access vlan <VLAN-de-usuarios>",
        "description": "description <qué hay conectado>",
    },
    "nxos": {
        "telnet": "no feature telnet",
        "vty-acl": "line vty → access-class <ACL> in",
        "password-strength": "password strength-check",
        "snmpv3-priv": "snmp-server user <usuario> <rol> auth sha <clave> priv aes-128 <clave>",
        "http-server": "no feature http-server",
        "nxapi": "nxapi https port 443 y limita el acceso con ACL, o no feature nxapi si no se usa",
        "exec-timeout": "line vty → exec-timeout 10",
        "syslog": "logging server <IP> use-vrf management",
        "ntp": "ntp server <IP> use-vrf management",
    },
    "huawei": {
        "telnet": "undo telnet server enable",
        "vty-telnet": "user-interface vty 0 4 → protocol inbound ssh",
        "vty-acl": "user-interface vty 0 4 → acl <2000-2999> inbound",
        "ssh": "stelnet server enable",
        "snmp-default": "undo snmp-agent community <comunidad>",
        "snmp-rw": "undo snmp-agent community <comunidad-de-escritura>",
        "snmp-v3": "snmp-agent sys-info version v3 (con usuarios v3 con autenticación y cifrado)",
        "syslog": "info-center loghost <IP>",
        "ntp": "ntp-service unicast-server <IP>",
        "http-server": "undo http server enable",
        "trunk-allowed": "en cada troncal: undo port trunk allow-pass vlan all; port trunk allow-pass vlan <lista>",
        "bpduguard": "puertos de acceso: stp edged-port enable; global: stp bpdu-protection",
        "description": "description <qué hay conectado>",
    },
    "exos": {
        "telnet": "disable telnet",
        "ssh": "enable ssh2",
        "http-server": "disable web http",
        "snmp-default": "configure snmp delete community readonly public (y private)",
        "snmp-rw": "configure snmp delete community readwrite <comunidad>",
        "syslog": "configure syslog add <IP> vr VR-Mgmt local0; enable log target syslog <IP> vr VR-Mgmt local0",
        "ntp": "configure sntp-client primary <IP> vr VR-Mgmt; enable sntp-client",
        "ntp-enable": "enable sntp-client",
        "vlan1": "configure vlan Default delete ports <puertos>",
        "description": "configure ports <puerto> display-string <texto>",
    },
    "aoscx": {
        "snmp-default": "no snmp-server community public",
        "snmp-v3": "snmpv3 user <usuario> auth sha auth-pass <clave> priv aes priv-pass <clave>",
        "telnet": "desactiva el servidor Telnet y usa solo SSH",
        "syslog": "logging <IP> vrf mgmt",
        "ntp": "ntp server <IP> vrf mgmt; ntp enable",
        "aaa": "tacacs-server/radius-server + aaa authentication login default group <grupo> local",
        "rest-rw": "https-server rest access-mode read-only",
        "trunk-allowed": "en cada troncal: vlan trunk allowed <lista>",
        "bpduguard": "en los puertos de acceso: spanning-tree port-type admin-edge; spanning-tree bpdu-guard",
        "description": "description <qué hay conectado>",
    },
}


def fix_for(vendor: str, check: str) -> str:
    return FIXES.get(vendor, {}).get(check) or (FIXES["ios"].get(check, "") if vendor == "nxos" else "")


# ======================================================================= utilidades
def blocks(config: str, header: str) -> dict[str, list[str]]:
    """Bloques indentados estilo Cisco/Huawei: {'interface Gi1/0/1': [líneas hijas], ...}."""
    out: dict[str, list[str]] = {}
    current = None
    for line in config.splitlines():
        if not line.strip() or line.strip() in ("!", "#"):
            current = None if line[:1] not in (" ", "\t") else current
            continue
        if line[:1] not in (" ", "\t"):
            current = line.strip() if line.startswith(header) else None
            if current:
                out[current] = []
        elif current:
            out[current].append(line.strip())
    return out


def has(config: str, pattern: str) -> bool:
    return re.search(pattern, config, re.M) is not None


def detect_vendor(config: str) -> str:
    if has(config, r"ArubaOS-CX|AOS-CX|^\s*ssh server vrf |^\s*https-server vrf "):
        return "aoscx"
    if has(config, r"^\s*sysname ") or has(config, r"^\s*display current-configuration") or has(config, r"^\s*port link-type "):
        return "huawei"
    if has(config, r"^configure snmp ") or has(config, r"^create vlan ") or has(config, r"^configure vlan "):
        return "exos"
    if has(config, r"^feature ") or has(config, r"^\s*vrf context "):
        return "nxos"
    if has(config, r"^interface ") or has(config, r"^hostname "):
        return "ios"
    return "desconocido"


def hostname(config: str, vendor: str) -> str:
    pat = {"huawei": r"^\s*sysname\s+(\S+)", "exos": r'^configure snmp sysName "?([^"\n]+)"?'}.get(vendor, r"^hostname\s+(\S+)")
    m = re.search(pat, config, re.M)
    return m.group(1).strip() if m else ""


# ======================================================================= Cisco IOS / NX-OS
def audit_cisco(config: str, nxos: bool = False) -> list[Finding]:
    f: list[Finding] = []

    # --- Gestión y acceso
    vty = {k: v for k, v in blocks(config, "line vty").items()}
    telnet_vty = [k for k, lines in vty.items()
                  if not any(re.match(r"transport input (ssh|none)\s*$", l) for l in lines)]
    if nxos:
        if has(config, r"^feature telnet"):
            f.append(Finding("ALTA", "telnet", "Telnet habilitado (feature telnet)."))
    elif telnet_vty:
        f.append(Finding("ALTA", "telnet", "Líneas VTY que admiten Telnet (falta 'transport input ssh').", telnet_vty))
    vty_no_acl = [k for k, lines in vty.items() if not any(l.startswith("access-class") for l in lines)]
    if vty_no_acl and not nxos:
        f.append(Finding("MEDIA", "vty-acl", "Líneas VTY sin access-class que limite el origen.", vty_no_acl))
    if not nxos and not has(config, r"^ip ssh version 2"):
        f.append(Finding("MEDIA", "ssh-v2", "No se fuerza SSH versión 2 ('ip ssh version 2')."))
    if has(config, r"^enable password "):
        f.append(Finding("ALTA", "enable-password", "Se usa 'enable password' en lugar de 'enable secret'."))
    weak_users = re.findall(r"^username (\S+) .*password (?:0|7) ", config, re.M)
    if weak_users:
        f.append(Finding("MEDIA", "user-password", "Usuarios locales con 'password' en lugar de 'secret'.", weak_users))
    if not nxos and not has(config, r"^service password-encryption"):
        f.append(Finding("BAJA", "password-encryption", "Falta 'service password-encryption'."))
    if not nxos and has(config, r"^ip http server"):
        f.append(Finding("MEDIA", "http-server", "Servidor HTTP sin cifrar activo ('ip http server')."))
    if not nxos and not has(config, r"^aaa new-model"):
        f.append(Finding("BAJA", "aaa", "AAA no habilitado ('aaa new-model'): sin TACACS+/RADIUS."))
    if not has(config, r"^banner (motd|login|exec)"):
        f.append(Finding("BAJA", "banner", "Sin banner de acceso."))

    lines_all = {**vty, **blocks(config, "line con"), **blocks(config, "line console")}
    no_timeout = [k for k, lines in lines_all.items() if any(re.match(r"exec-timeout 0( 0)?\s*$", l) for l in lines)]
    if no_timeout:
        f.append(Finding("MEDIA", "exec-timeout", "Sesiones de gestión sin tiempo de expiración (exec-timeout 0).", no_timeout))
    if nxos:
        if has(config, r"^no password strength-check"):
            f.append(Finding("MEDIA", "password-strength", "Comprobación de robustez de contraseñas desactivada."))
        weak_v3 = re.findall(r"^snmp-server user (\S+) (?!.*\bpriv\b).*\bauth\b", config, re.M)
        if weak_v3:
            f.append(Finding("MEDIA", "snmpv3-priv", "Usuarios SNMPv3 sin cifrado (falta 'priv').", weak_v3))
        if has(config, r"^feature http-server"):
            f.append(Finding("MEDIA", "http-server", "Servidor HTTP habilitado (feature http-server)."))
        if has(config, r"^feature nxapi") and not has(config, r"^nxapi https"):
            f.append(Finding("BAJA", "nxapi", "NX-API activo: comprueba que solo escucha por HTTPS y con ACL."))
    else:
        if not has(config, r"^no ip source-route"):
            f.append(Finding("BAJA", "source-route", "Falta 'no ip source-route'."))
        if not has(config, r"^login block-for "):
            f.append(Finding("BAJA", "login-block", "Sin protección ante fuerza bruta en el login ('login block-for')."))

    # --- SNMP
    comms = re.findall(r"^snmp-server community (\S+)(.*)$", config, re.M)
    default = [c for c, _ in comms if c.lower() in ("public", "private", "cisco")]
    if default:
        f.append(Finding("ALTA", "snmp-default", "Comunidades SNMP por defecto.", default))
    rw = [c for c, rest in comms if re.search(r"\b(RW|rw)\b|group network-admin", rest)]
    if rw:
        f.append(Finding("ALTA", "snmp-rw", "Comunidades SNMP con escritura (RW).", rw))
    no_acl = [c for c, rest in comms if not re.search(r"\b(RO|RW)\s+\S+|use-acl|use-ipv4acl|\bacl\b", rest, re.I)]
    if no_acl and not nxos:
        f.append(Finding("MEDIA", "snmp-acl", "Comunidades SNMP sin ACL de origen.", no_acl))

    # --- Registro y hora
    if not has(config, r"^logging (host )?\d+\.\d+\.\d+\.\d+|^logging server "):
        f.append(Finding("MEDIA", "syslog", "Sin servidor de syslog remoto."))
    if not has(config, r"^ntp server "):
        f.append(Finding("MEDIA", "ntp", "Sin servidor NTP configurado."))

    # --- Spanning tree e interfaces
    if not has(config, r"^spanning-tree mode (rapid-pvst|mst)") and not nxos and has(config, r"switchport"):
        f.append(Finding("BAJA", "stp-mode", "Spanning tree no está en rapid-pvst ni MST."))
    global_bpduguard = has(config, r"^spanning-tree portfast (edge )?bpduguard default") or \
        has(config, r"^spanning-tree port type edge bpduguard default")

    ifaces = blocks(config, "interface ")
    access, trunk_all, no_desc, no_guard, vlan1 = [], [], [], [], []
    for name, lines in ifaces.items():
        if re.match(r"interface (Vlan|vlan|Loopback|loopback|Port-channel|port-channel|mgmt|Tunnel|Null)", name):
            continue
        if any(l == "shutdown" for l in lines):
            continue
        short = name.split(" ", 1)[1]
        is_trunk = "switchport mode trunk" in lines
        is_access = "switchport mode access" in lines
        if is_access:
            access.append(short)
            if not any(l.startswith("description") for l in lines):
                no_desc.append(short)
            edge = any(re.match(r"spanning-tree (portfast|port type edge)", l) for l in lines)
            guard = any("bpduguard enable" in l for l in lines) or global_bpduguard
            if not (edge and guard):
                no_guard.append(short)
            if not any(l.startswith("switchport access vlan") for l in lines) or "switchport access vlan 1" in lines:
                vlan1.append(short)
        if is_trunk and not any(l.startswith("switchport trunk allowed vlan") for l in lines):
            trunk_all.append(short)

    if trunk_all:
        f.append(Finding("MEDIA", "trunk-allowed", "Troncales que permiten todas las VLAN (sin 'switchport trunk allowed vlan').", trunk_all))
    if no_guard:
        f.append(Finding("MEDIA", "bpduguard", "Puertos de acceso sin portfast/edge + BPDU guard.", no_guard))
    if vlan1:
        f.append(Finding("BAJA", "vlan1", "Puertos de acceso en la VLAN 1.", vlan1))
    if no_desc:
        f.append(Finding("BAJA", "description", "Puertos de acceso activos sin descripción.", no_desc))
    return f


# ======================================================================= Huawei VRP
def audit_huawei(config: str) -> list[Finding]:
    f: list[Finding] = []
    if has(config, r"^\s*telnet server enable") or has(config, r"^\s*telnet (ipv6 )?server-source"):
        f.append(Finding("ALTA", "telnet", "Servidor Telnet habilitado."))
    vty = blocks(config, "user-interface vty")
    vty_telnet = [k for k, lines in vty.items()
                  if any(re.match(r"protocol inbound (telnet|all)", l) for l in lines)]
    if vty_telnet:
        f.append(Finding("ALTA", "vty-telnet", "VTY que aceptan Telnet ('protocol inbound telnet/all').", vty_telnet))
    vty_no_acl = [k for k, lines in vty.items() if not any(l.startswith("acl ") for l in lines)]
    if vty_no_acl:
        f.append(Finding("MEDIA", "vty-acl", "VTY sin ACL de origen.", vty_no_acl))
    if not has(config, r"^\s*stelnet server enable"):
        f.append(Finding("MEDIA", "ssh", "STelnet (SSH) no habilitado."))
    comms = re.findall(r"^\s*snmp-agent community (read|write) (?:cipher )?(\S+)", config, re.M)
    default = [c for _, c in comms if c.lower() in ("public", "private")]
    if default:
        f.append(Finding("ALTA", "snmp-default", "Comunidades SNMP por defecto.", default))
    if any(mode == "write" for mode, _ in comms):
        f.append(Finding("ALTA", "snmp-rw", "Comunidades SNMP de escritura."))
    if has(config, r"^\s*snmp-agent sys-info version (all|v1|v2c|v1 v2c)"):
        f.append(Finding("BAJA", "snmp-v3", "SNMP v1/v2c habilitado; valora usar solo v3."))
    if not has(config, r"^\s*info-center loghost "):
        f.append(Finding("MEDIA", "syslog", "Sin servidor de syslog remoto (info-center loghost)."))
    if not has(config, r"^\s*ntp-service unicast-server "):
        f.append(Finding("MEDIA", "ntp", "Sin servidor NTP (ntp-service unicast-server)."))
    if has(config, r"^\s*http server enable") and not has(config, r"^\s*undo http server enable"):
        f.append(Finding("MEDIA", "http-server", "Servidor HTTP habilitado."))

    global_bpdu = has(config, r"^\s*stp bpdu-protection")
    ifaces = blocks(config, "interface ")
    trunk_all, no_desc, no_guard = [], [], []
    for name, lines in ifaces.items():
        if re.match(r"interface (Vlanif|LoopBack|NULL|Eth-Trunk|MEth)", name) or "shutdown" in lines:
            continue
        short = name.split(" ", 1)[1]
        if "port link-type access" in lines:
            if not any(l.startswith("description") for l in lines):
                no_desc.append(short)
            if "stp edged-port enable" not in lines or not global_bpdu:
                no_guard.append(short)
        if "port link-type trunk" in lines and any(re.match(r"port trunk allow-pass vlan .*\ball\b", l) for l in lines):
            trunk_all.append(short)
    if trunk_all:
        f.append(Finding("MEDIA", "trunk-allowed", "Troncales con 'allow-pass vlan all'.", trunk_all))
    if no_guard:
        f.append(Finding("MEDIA", "bpduguard", "Puertos de acceso sin edged-port + 'stp bpdu-protection' global.", no_guard))
    if no_desc:
        f.append(Finding("BAJA", "description", "Puertos de acceso sin descripción.", no_desc))
    return f


# ======================================================================= Extreme EXOS
def audit_exos(config: str) -> list[Finding]:
    f: list[Finding] = []
    # En EXOS Telnet viene activo de fábrica: si no aparece 'disable telnet', se asume activo.
    if has(config, r"^enable telnet") or not has(config, r"^disable telnet"):
        f.append(Finding("ALTA", "telnet", "Telnet activo (no aparece 'disable telnet')."))
    if not has(config, r"^enable ssh2"):
        f.append(Finding("MEDIA", "ssh", "SSH2 no habilitado ('enable ssh2')."))
    if has(config, r"^enable web http\b") or (not has(config, r"^disable web http") and not has(config, r"^enable web https")):
        f.append(Finding("MEDIA", "http-server", "Acceso web HTTP posiblemente activo (falta 'disable web http')."))
    comms = re.findall(r'^configure snmpv3 add community "?(\S+?)"? name', config, re.M) + \
        re.findall(r"^configure snmp add community (?:readonly|readwrite) (?:encrypted )?\"?(\S+?)\"?\s*$", config, re.M)
    default = [c for c in comms if c.lower() in ("public", "private")]
    if default:
        f.append(Finding("ALTA", "snmp-default", "Comunidades SNMP por defecto.", default))
    if has(config, r"^configure snmp add community readwrite"):
        f.append(Finding("ALTA", "snmp-rw", "Comunidad SNMP de escritura (readwrite)."))
    if not has(config, r"^configure syslog add "):
        f.append(Finding("MEDIA", "syslog", "Sin servidor de syslog remoto."))
    if not has(config, r"^configure sntp-client (primary|secondary) ") and not has(config, r"^configure ntp server"):
        f.append(Finding("MEDIA", "ntp", "Sin servidor SNTP/NTP."))
    if not has(config, r"^enable sntp-client") and has(config, r"^configure sntp-client"):
        f.append(Finding("MEDIA", "ntp-enable", "Servidor SNTP configurado pero 'enable sntp-client' no aparece."))
    if has(config, r"^configure vlan [Dd]efault add ports"):
        f.append(Finding("BAJA", "vlan1", "Puertos añadidos a la VLAN Default."))
    if not has(config, r"^configure ports .* display-string "):
        f.append(Finding("BAJA", "description", "Ningún puerto tiene display-string (descripción)."))
    return f


# ======================================================================= HPE Aruba AOS-CX
def audit_aoscx(config: str) -> list[Finding]:
    f: list[Finding] = []
    comms = re.findall(r"^\s*snmp-server community (\S+)", config, re.M)
    default = [c for c in comms if c.lower() in ("public", "private")]
    if default:
        f.append(Finding("ALTA", "snmp-default", "Comunidades SNMP por defecto.", default))
    if comms and not has(config, r"^\s*snmpv3 user "):
        f.append(Finding("BAJA", "snmp-v3", "Solo SNMP v1/v2c; valora usar SNMPv3."))
    if has(config, r"^\s*telnet server"):
        f.append(Finding("ALTA", "telnet", "Servidor Telnet habilitado."))
    if not has(config, r"^\s*logging \d+\.\d+\.\d+\.\d+|^\s*logging \S+\.\S+"):
        f.append(Finding("MEDIA", "syslog", "Sin servidor de syslog remoto."))
    if not has(config, r"^\s*ntp server "):
        f.append(Finding("MEDIA", "ntp", "Sin servidor NTP."))
    if not has(config, r"^\s*aaa authentication login "):
        f.append(Finding("BAJA", "aaa", "Sin AAA (TACACS+/RADIUS) para el login de gestión."))
    if has(config, r"^\s*https-server rest access-mode read-write"):
        f.append(Finding("MEDIA", "rest-rw", "API REST en modo lectura-escritura."))

    trunk_all, no_desc, no_guard = [], [], []
    for name, lines in blocks(config, "interface ").items():
        if not re.match(r"interface \d+/\d+/\d+", name) or "no shutdown" not in lines:
            continue
        short = name.split(" ", 1)[1]
        if any(l.startswith("vlan access") for l in lines):
            if not any(l.startswith("description") for l in lines):
                no_desc.append(short)
            edge = "spanning-tree port-type admin-edge" in lines
            guard = "spanning-tree bpdu-guard" in lines
            if not (edge and guard):
                no_guard.append(short)
        if any(re.match(r"vlan trunk allowed all", l) for l in lines):
            trunk_all.append(short)
    if trunk_all:
        f.append(Finding("MEDIA", "trunk-allowed", "Troncales con 'vlan trunk allowed all'.", trunk_all))
    if no_guard:
        f.append(Finding("MEDIA", "bpduguard", "Puertos de acceso sin admin-edge + bpdu-guard.", no_guard))
    if no_desc:
        f.append(Finding("BAJA", "description", "Puertos de acceso activos sin descripción.", no_desc))
    return f


AUDITORS = {"ios": audit_cisco, "nxos": lambda c: audit_cisco(c, nxos=True),
            "huawei": audit_huawei, "exos": audit_exos, "aoscx": audit_aoscx}


def audit_text(config: str, name: str = "-") -> Report:
    vendor = detect_vendor(config)
    if vendor not in AUDITORS:
        return Report(name, vendor, hostname(config, vendor), [], skipped=True)
    findings = AUDITORS[vendor](config)
    findings.sort(key=lambda x: -SEVERITIES[x.severity])
    return Report(name, vendor, hostname(config, vendor), findings)


# ======================================================================= salida
def _visible(r: Report, min_sev: int) -> list[Finding]:
    return [x for x in r.findings if SEVERITIES[x.severity] >= min_sev]


def _items(x: Finding, limit: int) -> str:
    return ", ".join(x.items[:limit]) + (" …" if len(x.items) > limit else "")


def render_text(reports: list[Report], min_sev: int) -> str:
    out = []
    for r in reports:
        if r.skipped:
            out.append(f"\n== {r.name}  ({r.file}) — no auditado: fabricante no soportado por la auditoría")
            continue
        fs = _visible(r, min_sev)
        out.append(f"\n== {r.name}  ({VENDOR_NAMES.get(r.vendor, r.vendor)}, {r.file}) — {len(fs)} hallazgo(s)")
        for x in fs:
            items = f": {_items(x, 12)}" if x.items else ""
            msg = x.message.rstrip(".") if items else x.message
            out.append(f"  [{x.severity:5}] {x.check:20} {msg}{items}")
            fix = fix_for(r.vendor, x.check)
            if fix:
                out.append(f"  {'':28}→ Corregir: {fix}")
    out.append("\n" + summary(reports, min_sev))
    return "\n".join(out)


def render_md(reports: list[Report], min_sev: int) -> str:
    out = ["# Informe de auditoría de configuraciones", "", summary(reports, min_sev), "",
           "| Equipo | Fabricante | Gravedad | Control | Hallazgo | Elementos | Cómo corregir |",
           "|---|---|---|---|---|---|---|"]
    for r in reports:
        if r.skipped:
            out.append(f"| {r.name} | — | — | — | No auditado: fabricante no soportado | | |")
            continue
        for x in _visible(r, min_sev):
            fix = fix_for(r.vendor, x.check).replace("|", "\\|")
            out.append(f"| {r.name} | {VENDOR_NAMES.get(r.vendor, r.vendor)} | {x.severity} | {x.check} | {x.message} | "
                       f"{_items(x, 20)} | `{fix}` |" if fix else
                       f"| {r.name} | {VENDOR_NAMES.get(r.vendor, r.vendor)} | {x.severity} | {x.check} | {x.message} | "
                       f"{_items(x, 20)} | |")
    return "\n".join(out) + "\n"


def render_csv(reports: list[Report], min_sev: int) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["fichero", "equipo", "fabricante", "gravedad", "control", "hallazgo", "elementos", "como_corregir"])
    for r in reports:
        if r.skipped:
            w.writerow([r.file, r.name, r.vendor, "", "", "no auditado: fabricante no soportado", "", ""])
            continue
        for x in _visible(r, min_sev):
            w.writerow([r.file, r.name, r.vendor, x.severity, x.check, x.message, " ".join(x.items),
                        fix_for(r.vendor, x.check)])
    return buf.getvalue()


HTML_STYLE = """
body{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;margin:2rem auto;max-width:1100px;color:#1f2328;padding:0 1rem}
h1{font-size:1.5rem;margin-bottom:.25rem}.sub{color:#59636e;margin-top:0}
table{border-collapse:collapse;width:100%;margin:1rem 0 2rem}th,td{border-bottom:1px solid #d1d9e0;padding:.45rem .6rem;text-align:left;vertical-align:top;font-size:.92rem}
th{background:#f6f8fa}.n{text-align:right}h2{font-size:1.15rem;margin-top:2rem;border-bottom:2px solid #d1d9e0;padding-bottom:.3rem}
.sev{display:inline-block;padding:.1rem .5rem;border-radius:1rem;font-size:.78rem;font-weight:600}
.ALTA{background:#ffebe9;color:#a40e26}.MEDIA{background:#fff8c5;color:#7d4e00}.BAJA{background:#ddf4ff;color:#0a3069}
code{background:#f6f8fa;padding:.1rem .35rem;border-radius:4px;font-size:.85rem}.items{color:#59636e;font-size:.85rem}
.skip{color:#59636e;font-style:italic}.ok{color:#1a7f37}footer{color:#59636e;font-size:.8rem;margin-top:2rem}
@media print{body{margin:0}h2{page-break-after:avoid}}
"""


def render_html(reports: list[Report], min_sev: int) -> str:
    from datetime import datetime
    from html import escape as e
    rows, sections = [], []
    for r in reports:
        if r.skipped:
            rows.append(f"<tr><td>{e(r.name)}</td><td class='skip' colspan='4'>No auditado: fabricante no soportado</td></tr>")
            continue
        fs = _visible(r, min_sev)
        c = {s: sum(1 for x in fs if x.severity == s) for s in SEVERITIES}
        rows.append(f"<tr><td><a href='#{e(r.name)}'>{e(r.name)}</a></td><td>{e(VENDOR_NAMES.get(r.vendor, r.vendor))}</td>"
                    + "".join(f"<td class='n'>{c[s] or ''}</td>" for s in SEVERITIES) + "</tr>")
        body = []
        for x in fs:
            fix = fix_for(r.vendor, x.check)
            items = f"<div class='items'>{e(_items(x, 30))}</div>" if x.items else ""
            body.append(f"<tr><td><span class='sev {x.severity}'>{x.severity}</span></td><td>{e(x.message)}{items}</td>"
                        f"<td>{'<code>' + e(fix) + '</code>' if fix else ''}</td></tr>")
        table = ("<table><tr><th>Gravedad</th><th>Hallazgo</th><th>Cómo corregir</th></tr>" + "".join(body) + "</table>"
                 if body else "<p class='ok'>✔ Sin hallazgos.</p>")
        sections.append(f"<h2 id='{e(r.name)}'>{e(r.name)} <small class='sub'>· {e(VENDOR_NAMES.get(r.vendor, r.vendor))} · "
                        f"{e(r.file)}</small></h2>{table}")
    return f"""<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"><title>Auditoría de configuraciones</title>
<style>{HTML_STYLE}</style></head><body>
<h1>Informe de auditoría de configuraciones</h1>
<p class="sub">{e(summary(reports, min_sev))} · {datetime.now():%d/%m/%Y %H:%M}</p>
<table><tr><th>Equipo</th><th>Fabricante</th><th class="n">Alta</th><th class="n">Media</th><th class="n">Baja</th></tr>{''.join(rows)}</table>
{''.join(sections)}
<footer>Generado con NetKit. Los comandos de «Cómo corregir» son orientativos: revisa la sintaxis para tu versión y pruébalos antes en un laboratorio.</footer>
</body></html>
"""


def summary(reports: list[Report], min_sev: int) -> str:
    counts = {s: 0 for s in SEVERITIES}
    for r in reports:
        for x in r.findings:
            counts[x.severity] += 1
    parts = [f"{s}: {n}" for s, n in counts.items() if SEVERITIES[s] >= min_sev]
    audited = sum(1 for r in reports if not r.skipped)
    skipped = len(reports) - audited
    return (f"Equipos analizados: {audited}" + (f" (+{skipped} no soportado{'s' if skipped > 1 else ''})" if skipped else "")
            + " · " + " · ".join(parts))


def collect_files(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            files += sorted(x for x in p.rglob("*") if x.is_file() and x.suffix.lower() in (".cfg", ".conf", ".txt", ".cnf"))
        elif p.is_file():
            files.append(p)
    return files


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Auditoría de buenas prácticas en configuraciones (Cisco, Huawei, Extreme EXOS, Aruba AOS-CX).")
    ap.add_argument("paths", nargs="+", help="ficheros o carpetas con configuraciones")
    ap.add_argument("-f", "--format", choices=["text", "html", "md", "csv"], default="text",
                    help="html: informe para abrir en el navegador (con -o auditoria.html)")
    ap.add_argument("-o", "--output", help="fichero de salida (por defecto, pantalla)")
    ap.add_argument("--min-severity", choices=list(SEVERITIES), default="BAJA")
    args = ap.parse_args(argv)

    files = collect_files(args.paths)
    if not files:
        print("No se encontraron ficheros de configuración.", file=sys.stderr)
        return 2
    reports = [audit_text(p.read_text(encoding="utf-8", errors="replace"), str(p)) for p in files]
    min_sev = SEVERITIES[args.min_severity]
    text = {"text": render_text, "html": render_html, "md": render_md, "csv": render_csv}[args.format](reports, min_sev)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(summary(reports, min_sev) + f" → {args.output}")
    else:
        print(text)
    return 1 if any(x.severity == "ALTA" for r in reports for x in r.findings) else 0


if __name__ == "__main__":
    sys.exit(main())
