"""Pruebas de inventory.py, mass_change.py y compare_configs.py (sin red)."""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import compare_configs as cmp  # noqa: E402
import inventory as inv  # noqa: E402
import mass_change as mc  # noqa: E402
from backup_configs import Device  # noqa: E402

IOS_XE = """Cisco IOS XE Software, Version 17.09.04a
Cisco IOS Software [Cupertino], Catalyst L3 Switch Software (CAT9K_IOSXE), Version 17.9.4a, RELEASE SOFTWARE (fc3)
core-01 uptime is 12 weeks, 3 days, 2 hours, 1 minute
cisco C9300-48P (X86) processor with 1331521K/6147K bytes of memory.
Processor board ID FOC2233X0ZZ
Model Number                       : C9300-48P
System Serial Number               : FOC2233X0ZZ
"""
IOS = """Cisco IOS Software, C2960X Software (C2960X-UNIVERSALK9-M), Version 15.2(7)E8, RELEASE SOFTWARE (fc1)
acc-01 uptime is 1 year, 2 weeks
cisco WS-C2960X-48FPD-L (APM86XXX) processor (revision C0) with 524288K bytes of memory.
Processor board ID FOC1234A5BC
"""
NXOS = """Cisco Nexus Operating System (NX-OS) Software
  NXOS: version 10.3(4a) [Feature Release]
  cisco Nexus9000 C93180YC-EX chassis
  Processor Board ID FDO21234ABC
  Device name: leaf-01
Kernel uptime is 120 day(s), 3 hour(s), 5 minute(s), 10 second(s)
"""
EXOS = """Switch      : 800745-00-04 1940G-01234 Rev 4.0 BootROM: 2.0.1.6    IMG: 32.7.1.9
Image   : ExtremeXOS version 32.7.1.9-patch1-14 by release-manager
SysName:          acc-exos-01
System Type:      X440G2-48p-10G4
System UpTime:    40 days 2 hours 11 minutes 3 seconds
"""
HUAWEI = """Huawei Versatile Routing Platform Software
VRP (R) software, Version 5.170 (S5735 V200R022C00SPC500)
HUAWEI S5735-L48T4X-A1 Routing Switch uptime is 0 week, 6 days, 2 hours, 1 minute
ESN of slot 0: 2102351234ABC
"""
AOSCX = """Version      : FL.10.13.1010
Hostname                        : cx-01
Product Name                    : JL659A 6300M 48SR5 CL6 PoE 4SFP56 Swch
Chassis Serial Nbr              : SG0XXXX123
Up Time                         : 3 weeks 2 days
"""
FORTI = """Version: FortiGate-60F v7.2.8,build1639,240313 (GA.M)
Serial-Number: FGT60FTK2209ABCD
Hostname: fw-01
"""
JUNOS = """Hostname: ex-01
Model: ex4300-48t
Junos: 22.4R3-S1.7
Chassis                                JN1234ABCDEF      EX4300-48T
"""
PANOS = """hostname: pa-01
model: PA-440
serial: 012345678901
sw-version: 11.1.2-h3
uptime: 10 days, 2:03:04
"""


class TestInventoryParsers(unittest.TestCase):
    def check(self, dtype, text, **expected):
        got = inv.parse_output(dtype, text)
        for k, v in expected.items():
            self.assertEqual(got[k], v, f"{dtype}.{k}")

    def test_parsers(self):
        self.check("cisco_xe", IOS_XE, version="17.09.04a", model="C9300-48P", serial="FOC2233X0ZZ",
                   hostname="core-01", product="cisco_iosxe")
        self.check("cisco_ios", IOS, version="15.2(7)E8", model="WS-C2960X-48FPD-L", serial="FOC1234A5BC",
                   product="cisco_ios")
        self.check("cisco_nxos", NXOS, version="10.3(4a)", model="Nexus9000 C93180YC-EX", serial="FDO21234ABC",
                   hostname="leaf-01")
        self.check("extreme_exos", EXOS, version="32.7.1.9-patch1-14", model="X440G2-48p-10G4",
                   serial="1940G-01234", hostname="acc-exos-01")
        self.check("huawei", HUAWEI, version="V200R022C00SPC500", model="S5735-L48T4X-A1", serial="2102351234ABC")
        self.check("aruba_aoscx", AOSCX, version="10.13.1010", serial="SG0XXXX123", hostname="cx-01")
        self.check("fortinet", FORTI, version="7.2.8", model="FortiGate-60F", serial="FGT60FTK2209ABCD")
        self.check("juniper_junos", JUNOS, version="22.4R3-S1.7", model="ex4300-48t", serial="JN1234ABCDEF",
                   product="juniper_junos")
        self.check("paloalto_panos", PANOS, version="11.1.2-h3", model="PA-440", serial="012345678901")

    def test_outputs_and_netalert_export(self):
        rows = [
            {"name": "a", "host": "1", "device_type": "cisco_xe", "status": "OK", "netalert_product": "cisco_iosxe",
             "version": "17.9.4a", "model": "C9300-48P"},
            {"name": "b", "host": "2", "device_type": "cisco_xe", "status": "OK", "netalert_product": "cisco_iosxe",
             "version": "17.9.4a", "model": "C9300-24T"},
            {"name": "c", "host": "3", "device_type": "fortinet", "status": "OK", "netalert_product": "fortinet_fortios",
             "version": "7.2.8", "model": "FortiGate-60F"},
            {"name": "d", "host": "4", "device_type": "cisco_xe", "status": "ERROR", "error": "timeout"},
        ]
        with tempfile.TemporaryDirectory() as d:
            paths = inv.write_outputs(rows, Path(d))
            self.assertIn("17.9.4a", paths["versions"].read_text())
            self.assertIn("2 equipo(s)", paths["versions"].read_text())
            export = paths["netalert"].read_text()
            self.assertIn("/importar\ncisco_iosxe 17.9.4a\nfortinet_fortios 7.2.8", export)
            self.assertIn("timeout", paths["csv"].read_text())


class FakeConn:
    responses = {}

    def __init__(self, **kw):
        self.host = kw["host"]
        self.config = "hostname x\nntp server 1.1.1.1\n"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def enable(self):
        pass

    def send_command(self, cmd, read_timeout=0, expect_string=None):
        return self.config

    def send_config_set(self, cmds, **kw):
        out = self.responses.get(self.host, "")
        if "Invalid" not in out:
            self.config += "\n".join(cmds) + "\n"
        return "\n".join(cmds) + "\n" + out

    def save_config(self):
        self.saved = True


class TestMassChange(unittest.TestCase):
    def setUp(self):
        sys.modules["netmiko"] = types.SimpleNamespace(ConnectHandler=FakeConn)
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        sys.modules.pop("netmiko", None)

    def test_parse_and_plan(self):
        s = mc.parse_commands("# comentario\nntp server 10.0.0.1\n[extreme_exos]\nconfigure sntp-client primary 10.0.0.1\n")
        devs = [Device("a", "1", "cisco_ios"), Device("b", "2", "extreme_exos")]
        plans = mc.build_plan(devs, s)
        self.assertEqual(plans[0].commands, ["ntp server 10.0.0.1"])
        self.assertEqual(plans[1].commands, ["configure sntp-client primary 10.0.0.1"])

    def test_error_detection(self):
        self.assertTrue(mc.find_errors("ntp srv\n% Invalid input detected at '^' marker."))
        self.assertTrue(mc.find_errors("Error: Unrecognized command found at '^' position."))
        self.assertTrue(mc.find_errors("syntax error, expecting <command>"))
        self.assertFalse(mc.find_errors("ntp server 10.0.0.1\nsw1(config)#"))

    def test_apply_creates_backup_and_diff(self):
        o = mc.apply_one(mc.Plan(Device("sw1", "1.1.1.1", "cisco_ios"), ["ntp server 10.0.0.2"]),
                         ("u", "p", ""), self.tmp, True, 5)
        self.assertEqual(o.status, "OK")
        self.assertEqual(o.diff_lines, 1)
        self.assertTrue((self.tmp / "sw1.antes.cfg").exists())
        self.assertIn("+ntp server 10.0.0.2", (self.tmp / "sw1.diff").read_text())

    def test_stop_on_first_error(self):
        FakeConn.responses = {"2": "% Invalid input detected at '^' marker."}
        plans = [mc.Plan(Device(n, h, "cisco_ios"), ["ntp server 9.9.9.9"]) for n, h in (("a", "1"), ("b", "2"), ("c", "3"))]
        out = mc.run(plans, ("u", "p", ""), self.tmp, False, 5, 1, True)
        self.assertEqual([o.status for o in out], ["OK", "ERROR", "NO EJECUTADO"])
        out = mc.run(plans, ("u", "p", ""), self.tmp / "x", False, 5, 1, False)
        self.assertEqual([o.status for o in out], ["OK", "ERROR", "OK"])
        FakeConn.responses = {}

    def test_dry_run_touches_nothing(self):
        inv_file = self.tmp / "inv.csv"
        inv_file.write_text("name,host,device_type\nsw1,1.1.1.1,cisco_ios\n")
        cmds = self.tmp / "c.txt"
        cmds.write_text("ntp server 10.0.0.2\n")
        cwd = os.getcwd()
        os.chdir(self.tmp)            # carpeta vacía: no depende de lo que haya en la del usuario
        try:
            self.assertEqual(mc.main(["-i", str(inv_file), "-c", str(cmds)]), 0)
            self.assertFalse((self.tmp / "cambios").exists())
        finally:
            os.chdir(cwd)


class TestCompare(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def w(self, rel, text):
        p = self.tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def test_two_files_and_html(self):
        a = self.w("a.cfg", "! Last configuration change at 10:00\nhostname sw1\nntp server 1.1.1.1\n")
        b = self.w("b.cfg", "! Last configuration change at 11:00\nhostname sw1\nntp server 2.2.2.2\n")
        report = self.tmp / "r.html"
        self.assertEqual(cmp.main([str(a), str(b), "--html", str(report)]), 1)
        self.assertIn("diff_chg", report.read_text())
        self.assertIn("+1 / -1", report.read_text())
        same = self.w("c.cfg", "! Last configuration change at 12:00\nhostname sw1\nntp server 1.1.1.1\n")
        self.assertEqual(cmp.main([str(a), str(same)]), 0)        # solo cambia la marca de tiempo

    def test_device_between_dates(self):
        self.w("backups/2026-11-01/sw1.cfg", "hostname sw1\nvlan 10\n")
        self.w("backups/2026-11-10/sw1.cfg", "hostname sw1\nvlan 10\n")
        self.w("backups/2026-11-21/sw1.cfg", "hostname sw1\nvlan 10\nvlan 20\n")
        self.assertEqual(cmp.main(["--device", "sw1", "--backups", str(self.tmp / "backups")]), 1)
        self.assertEqual(cmp.main(["--device", "sw1", "--backups", str(self.tmp / "backups"),
                                   "--from", "2026-11-01", "--to", "2026-11-10"]), 0)

    def test_consistency_ignores_device_specific(self):
        ref = self.w("ref.cfg", "hostname plantilla\ninterface Gi1/0/1\n description X\n switchport mode access\nntp server 1.1.1.1\n")
        ok = self.w("sw2.cfg", "hostname sw2\ninterface Gi1/0/1\n description PC\n switchport mode access\nntp server 1.1.1.1\n")
        bad = self.w("sw3.cfg", "hostname sw3\ninterface Gi1/0/1\n switchport mode access\n")
        self.assertEqual(cmp.main(["--reference", str(ref), str(ok)]), 0)
        self.assertEqual(cmp.main(["--reference", str(ref), str(ok), str(bad)]), 1)


# Los tests ejecutan los scripts, que escriben en pantalla y en el log: se silencia para que
# solo se vea el resultado de unittest (puntos y "OK").
import io as _io  # noqa: E402
import logging as _logging  # noqa: E402

_saved_stdout = None


def setUpModule():
    global _saved_stdout
    _saved_stdout, sys.stdout = sys.stdout, _io.StringIO()
    _logging.disable(_logging.CRITICAL)


def tearDownModule():
    sys.stdout = _saved_stdout
    _logging.disable(_logging.NOTSET)


if __name__ == "__main__":
    unittest.main()


class FakeCommitConn(FakeConn):
    committed = []

    def send_config_set(self, cmds, **kw):
        assert kw.get("exit_config_mode") is False
        return super().send_config_set(cmds, **kw)

    def commit(self):
        FakeCommitConn.committed.append(self.host)
        return "commit complete"

    def send_command_timing(self, cmd):
        FakeCommitConn.committed.append(f"descartado:{self.host}")
        return ""

    def exit_config_mode(self):
        return ""


class TestCommitPlatforms(unittest.TestCase):
    def setUp(self):
        sys.modules["netmiko"] = types.SimpleNamespace(ConnectHandler=FakeCommitConn)
        FakeCommitConn.committed = []
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        sys.modules.pop("netmiko", None)
        FakeConn.responses = {}

    def test_junos_commits_and_rolls_back_on_error(self):
        ok = mc.apply_one(mc.Plan(Device("j1", "10", "juniper_junos"), ["set system ntp server 10.0.0.1"]),
                          ("u", "p", ""), self.tmp, False, 5)
        self.assertEqual(ok.status, "OK")
        FakeConn.responses = {"11": "syntax error, expecting <command>"}
        bad = mc.apply_one(mc.Plan(Device("j2", "11", "juniper_junos"), ["set systm ntp"]),
                           ("u", "p", ""), self.tmp, False, 5)
        self.assertEqual(bad.status, "ERROR")
        self.assertEqual(FakeCommitConn.committed, ["10", "descartado:11"])


class TestGroupCredentials(unittest.TestCase):
    def test_group_and_fallback(self):
        from backup_configs import Credentials
        env = {"NETKIT_USER": "general", "NETKIT_PASS": "pg",
               "NETKIT_USER_LAB_CISCO": "admin", "NETKIT_PASS_LAB_CISCO": "admin", "NETKIT_SECRET_LAB_CISCO": "en"}
        c = Credentials(env=env).prepare([Device("r1", "1", "cisco_ios", group="lab-cisco"),
                                          Device("x1", "2", "extreme_exos", group="lab-exos"),
                                          Device("s1", "3", "cisco_ios")])
        self.assertEqual(c.for_device(Device("r1", "1", "cisco_ios", group="lab-cisco")), ("admin", "admin", "en"))
        self.assertEqual(c.for_device(Device("x1", "2", "extreme_exos", group="lab-exos")), ("general", "pg", ""))
        self.assertEqual(c.for_device(Device("s1", "3", "cisco_ios")), ("general", "pg", ""))
        self.assertEqual(Credentials.group_key("lab-cisco 2"), "LAB_CISCO_2")

    def test_prompts_once_per_group(self):
        import builtins, getpass
        from backup_configs import Credentials
        asked = []
        orig_input, orig_getpass = builtins.input, getpass.getpass
        builtins.input = lambda prompt="": asked.append(prompt) or "u"
        getpass.getpass = lambda prompt="": asked.append(prompt) or "p"
        try:
            env = {"NETKIT_USER_LAB_SRL": "admin"}                       # usuario del grupo, sin contraseña
            c = Credentials(env=env).prepare([Device("a", "1", "nokia_srl", group="lab-srl"),
                                              Device("b", "2", "nokia_srl", group="lab-srl"),
                                              Device("c", "3", "cisco_ios")])
        finally:
            builtins.input, getpass.getpass = orig_input, orig_getpass
        self.assertEqual(asked, ["Contraseña (grupo LAB_SRL): ", "Usuario: ", "Contraseña: "])
        self.assertEqual(c.for_device(Device("a", "1", "nokia_srl", group="lab-srl")), ("admin", "p", ""))

    def test_mass_change_uses_group_credentials(self):
        from backup_configs import Credentials
        seen = []
        def applier(plan, creds, outdir, save, timeout):
            seen.append((plan.device.name, creds[0]))
            return mc.Outcome(plan.device, "OK")
        c = Credentials(env={"NETKIT_USER": "g", "NETKIT_PASS": "p", "NETKIT_USER_CORE": "c", "NETKIT_PASS_CORE": "p"})
        plans = [mc.Plan(Device("a", "1", "cisco_ios", group="core"), ["x"]), mc.Plan(Device("b", "2", "cisco_ios"), ["x"])]
        c.prepare([p.device for p in plans])
        mc.run(plans, c, Path(tempfile.mkdtemp()), False, 5, 1, True, applier=applier)
        self.assertEqual(seen, [("a", "c"), ("b", "g")])


class TestIolDetection(unittest.TestCase):
    def test_iol_17_is_iosxe(self):
        iol = ("Cisco IOS Software, Linux Software (X86_64BI_LINUX-ADVENTERPRISEK9-M), Version 17.18.2, RELEASE SOFTWARE (fc1)\n"
               "r-cisco uptime is 1 hour, 5 minutes\nLinux Unix (i686) processor with 2068000K bytes of memory.\n")
        got = inv.parse_output("cisco_ios", iol)
        self.assertEqual((got["product"], got["version"], got["model"], got["hostname"]),
                         ("cisco_iosxe", "17.18.2", "IOL", "r-cisco"))
        self.assertEqual(inv.parse_output("cisco_ios", IOS)["product"], "cisco_ios")   # 15.2 sigue siendo IOS


class TestExosPrompt(unittest.TestCase):
    def test_prompt_not_matched_inside_config(self):
        import re
        from backup_configs import EXOS_PROMPT, cmd_kwargs
        cfg = '#\n# Module devmgr configuration.\n#\nconfigure snmp sysName "exos1"\n'
        self.assertIsNone(re.search(EXOS_PROMPT, cfg))
        self.assertTrue(re.search(EXOS_PROMPT, cfg + "* exos1.12 # "))
        self.assertTrue(re.search(EXOS_PROMPT, cfg + "exos1.3 #"))
        self.assertEqual(cmd_kwargs("cisco_ios"), {})

    def test_paramiko_info_filtered(self):
        import logging
        from backup_configs import _QuietLibs
        f = _QuietLibs()
        mk = lambda n, l: logging.LogRecord(n, l, "", 0, "x", None, None)
        self.assertFalse(f.filter(mk("paramiko.transport", logging.INFO)))
        self.assertTrue(f.filter(mk("backup", logging.INFO)))


class TestMikrotik(unittest.TestCase):
    def test_parse_and_normalize(self):
        import backup_configs as b
        out = """  name: R1
                   uptime: 1w2d3h
                  version: 7.16.2 (stable)
               board-name: CCR2004-1G-12S+2XS
             routerboard: yes
            serial-number: HE408ABCDEF"""
        d = inv.parse_output("mikrotik_routeros", out)
        self.assertEqual((d["hostname"], d["version"], d["model"], d["serial"], d["product"]),
                         ("R1", "7.16.2", "CCR2004-1G-12S+2XS", "HE408ABCDEF", "mikrotik_routeros"))
        a = "# 2026-11-23 10:00:00 by RouterOS 7.16.2\n# software id = AB12-CD34\n/system identity set name=R1\n"
        c = "# 2026-11-24 09:00:00 by RouterOS 7.16.2\n# software id = AB12-CD34\n/system identity set name=R1\n"
        self.assertEqual(b.normalize(a), b.normalize(c))


class TestSameDayChange(unittest.TestCase):
    def test_second_run_same_day_detects_change(self):
        import tempfile
        from pathlib import Path
        import backup_configs as b
        out = Path(tempfile.mkdtemp())
        today = out / "2026-12-06"
        today.mkdir()
        dev = b.Device(name="sw1", host="1.1.1.1", device_type="extreme_exos")
        cfgs = iter(["#\nconfigure snmp sysName \"sw1\"\n" + "x" * 60, "#\nconfigure snmp sysName \"sw1\"\nconfigure snmp sysContact \"p\"\n" + "x" * 60])
        orig = b.fetch_config
        b.fetch_config = lambda *a, **k: next(cfgs)
        try:
            r1 = b.backup_one(dev, ("u", "p", ""), out, today, 5)
            r2 = b.backup_one(dev, ("u", "p", ""), out, today, 5)
        finally:
            b.fetch_config = orig
        self.assertFalse(r1.changed)
        self.assertTrue(r2.changed)
        self.assertIn('+configure snmp sysContact "p"', (today / "sw1.diff").read_text())


class TestAuditReport(unittest.TestCase):
    def test_unsupported_vendor_is_skipped_and_html_has_fixes(self):
        import audit_config as a
        r = a.audit_text("set / system name host-name srl1\n" * 3, "srl1.cfg")
        self.assertTrue(r.skipped)
        self.assertEqual(r.findings, [])
        bad = a.audit_text(Path("examples/cisco_mal.cfg").read_text(), "cisco_mal.cfg")
        self.assertIn("+1 no soportado", a.summary([bad, r], 1))
        html = a.render_html([bad, r], 1)
        self.assertIn("<code>ip ssh version 2</code>", html)
        self.assertIn("No auditado: fabricante no soportado", html)
        self.assertIn("Corregir: ip ssh version 2", a.render_text([bad], 1))
