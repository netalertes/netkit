"""python3 -m unittest discover -s tests"""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import audit_config as audit  # noqa: E402
import backup_configs as backup  # noqa: E402

EX = ROOT / "examples"


def checks(name):
    return {f.check for f in audit.audit_text((EX / name).read_text(), name).findings}


class TestAudit(unittest.TestCase):
    def test_vendor_detection(self):
        self.assertEqual(audit.detect_vendor((EX / "cisco_mal.cfg").read_text()), "ios")
        self.assertEqual(audit.detect_vendor((EX / "huawei.cfg").read_text()), "huawei")
        self.assertEqual(audit.detect_vendor((EX / "exos.cfg").read_text()), "exos")
        self.assertEqual(audit.detect_vendor("feature lacp\ninterface Ethernet1/1\n"), "nxos")

    def test_good_cisco_is_clean(self):
        self.assertEqual(checks("cisco_bien.cfg"), set())

    def test_bad_cisco(self):
        c = checks("cisco_mal.cfg")
        for expected in ("telnet", "enable-password", "snmp-default", "snmp-rw", "trunk-allowed", "bpduguard", "ntp", "syslog"):
            self.assertIn(expected, c)

    def test_shutdown_ports_ignored(self):
        r = audit.audit_text((EX / "cisco_mal.cfg").read_text())
        desc = next(f for f in r.findings if f.check == "description")
        self.assertEqual(desc.items, ["GigabitEthernet1/0/1"])

    def test_huawei_and_exos(self):
        self.assertTrue({"telnet", "vty-telnet", "snmp-default", "trunk-allowed"} <= checks("huawei.cfg"))
        self.assertTrue({"telnet", "snmp-default", "vlan1"} <= checks("exos.cfg"))

    def test_outputs_and_exit_code(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "r.md"
            self.assertEqual(audit.main([str(EX / "cisco_bien.cfg"), "-f", "md", "-o", str(out)]), 0)
            self.assertIn("| Equipo |", out.read_text())
            self.assertEqual(audit.main([str(EX), "-f", "csv", "-o", str(Path(d) / "r.csv")]), 1)


class TestBackup(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.inv = self.tmp / "inv.csv"
        self.inv.write_text("# comentario\nname,host,device_type,port,command,group\n"
                            "sw1,10.0.0.1,cisco_ios,22,,acceso\nsw2,10.0.0.2,extreme_exos,,,core\n"
                            "fw,10.0.0.3,raro,22,show conf,core\n")
        self.configs = {"10.0.0.1": "! Last configuration change at 10:00\nhostname sw1\n" + "interface Gi1/0/1\n" * 5,
                        "10.0.0.2": "configure snmp sysName \"sw2\"\n" * 5,
                        "10.0.0.3": RuntimeError("Authentication failed.")}
        configs = self.configs

        class FakeConn:
            def __init__(self, **kw):
                self.host = kw["host"]
                if isinstance(configs[self.host], Exception):
                    raise configs[self.host]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def enable(self):
                pass

            def send_command(self, cmd, read_timeout=0, expect_string=None):
                if "sysName" in configs[self.host]:          # EXOS: debe esperar el prompt completo
                    assert expect_string, "EXOS sin expect_string"
                return configs[self.host]

        sys.modules["netmiko"] = types.SimpleNamespace(ConnectHandler=FakeConn)

    def tearDown(self):
        sys.modules.pop("netmiko", None)

    def test_inventory(self):
        devs = backup.load_inventory(str(self.inv))
        self.assertEqual([d.name for d in devs], ["sw1", "sw2", "fw"])
        self.assertEqual(devs[1].port, 22)
        self.assertEqual([d.name for d in backup.load_inventory(str(self.inv), "core")], ["sw2", "fw"])

    def test_unknown_type_without_command_fails(self):
        self.inv.write_text("name,host,device_type\nx,1.1.1.1,raro\n")
        with self.assertRaises(ValueError):
            backup.load_inventory(str(self.inv))

    def test_normalize_ignores_timestamps(self):
        a = "! Last configuration change at 10:00\nhostname x\n"
        b = "! Last configuration change at 11:00\nhostname x\n"
        self.assertEqual(backup.normalize(a), backup.normalize(b))

    def test_full_run_and_change_detection(self):
        os.environ.update(NETKIT_USER="u", NETKIT_PASS="p")
        out = self.tmp / "backups"
        old = out / "2000-01-01"
        old.mkdir(parents=True)
        (old / "sw1.cfg").write_text("! Last configuration change at 09:00\nhostname sw1\n" + "interface Gi1/0/1\n" * 5)
        (old / "sw2.cfg").write_text("configure snmp sysName \"viejo\"\n" * 5)
        rc = backup.main(["-i", str(self.inv), "-o", str(out), "-w", "2"])
        self.assertEqual(rc, 2)  # fw falla
        today = sorted(p for p in out.iterdir() if p.name != "2000-01-01")[0]
        self.assertTrue((today / "sw1.cfg").exists())
        self.assertFalse((today / "sw1.diff").exists())   # solo cambió la marca de tiempo
        self.assertTrue((today / "sw2.diff").exists())    # cambió el sysName
        report = (today / "_informe.csv").read_text()
        self.assertIn("Authentication failed", report)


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
