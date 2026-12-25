"""Pruebas de netbox_sync.py con un NetBox simulado (sin red)."""
import contextlib
import csv
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import netbox_sync as ns  # noqa: E402


class FakeNB:
    """NetBox en memoria con la misma interfaz que ns.NetBox."""

    def __init__(self):
        self.db = {p: [] for p in ("/dcim/devices/", "/dcim/sites/", "/dcim/manufacturers/", "/dcim/device-types/",
                                   "/dcim/device-roles/", "/dcim/platforms/", "/dcim/interfaces/",
                                   "/ipam/ip-addresses/", "/extras/custom-fields/")}
        self.next_id = 1
        self.calls = []
        self.base = "http://nb/api"

    def _match(self, obj, params):
        for k, v in params.items():
            if v in (None, "") or k == "limit":
                continue
            if k in ("site", "role"):
                if (obj.get(k) or {}).get("slug") != v:
                    return False
            elif k == "address":
                if obj.get("address", "").split("/")[0] != v:
                    return False
            elif obj.get(k) != v:
                return False
        return True

    def all(self, path, **params):
        return [o for o in self.db[path] if self._match(o, params)]

    def first(self, path, **params):
        res = self.all(path, **params)
        return res[0] if res else None

    def post(self, path, data):
        self.calls.append(("POST", path, data))
        obj = {"id": self.next_id, **data}
        self.next_id += 1
        self.db[path].append(obj)
        return obj

    def patch(self, path, data):
        self.calls.append(("PATCH", path, data))
        base, oid = path.rstrip("/").rsplit("/", 1)
        obj = next(o for o in self.db[base + "/"] if o["id"] == int(oid))
        for k, v in data.items():
            if k == "custom_fields":
                obj.setdefault("custom_fields", {}).update(v)
            else:
                obj[k] = v
        return obj


def nb_device(i, name, ip=None, platform=None, cf=None, role="core", site="lab", manu=None, serial=""):
    return {"id": i, "name": name, "serial": serial, "status": "active",
            "primary_ip4": {"address": ip} if ip else None,
            "platform": {"name": platform, "slug": ns.slugify(platform)} if platform else None,
            "device_type": {"manufacturer": {"name": manu}} if manu else {},
            "role": {"slug": role}, "site": {"slug": site}, "custom_fields": cf or {}, "tags": []}


class TestDeviceType(unittest.TestCase):
    def test_guess(self):
        g = lambda **kw: ns.guess_device_type(nb_device(1, "x", **kw))
        self.assertEqual(g(platform="Cisco IOS XE"), "cisco_xe")
        self.assertEqual(g(platform="NX-OS"), "cisco_nxos")
        self.assertEqual(g(platform="Cisco IOS"), "cisco_ios")
        self.assertEqual(g(platform="Extreme EXOS"), "extreme_exos")
        self.assertEqual(g(platform="Huawei VRP"), "huawei")
        self.assertEqual(g(platform="ArubaOS-CX"), "aruba_aoscx")
        self.assertEqual(g(platform="Junos"), "juniper_junos")
        self.assertEqual(g(platform="extreme_exos"), "extreme_exos")          # nombre = driver Netmiko
        self.assertEqual(g(platform="IOS", cf={"netkit_device_type": "cisco_xe"}), "cisco_xe")  # manda el campo
        self.assertEqual(g(manu="MikroTik"), "mikrotik_routeros")
        self.assertEqual(g(), "")

    def test_manufacturer(self):
        self.assertEqual(ns.manufacturer_for("cisco_xe"), "Cisco")
        self.assertEqual(ns.manufacturer_for("extreme_exos"), "Extreme Networks")
        self.assertEqual(ns.manufacturer_for("nokia_srl"), "Nokia")


class TestExport(unittest.TestCase):
    def setUp(self):
        self.nb = FakeNB()
        self.nb.db["/dcim/devices/"] = [
            nb_device(1, "r-cisco", "172.30.31.15/24", "Cisco IOS XE"),
            nb_device(2, "exos1", "172.30.31.11/24", "extreme_exos", role="acceso"),
            nb_device(3, "sin-ip", None, "Cisco IOS"),
            nb_device(4, "raro", "10.0.0.9/32", "Desconocido OS"),
        ]

    def test_rows_and_skipped(self):
        rows, skipped = ns.export_inventory(self.nb)
        self.assertEqual([r["name"] for r in rows], ["exos1", "r-cisco"])
        self.assertEqual(rows[1]["host"], "172.30.31.15")
        self.assertEqual(rows[1]["device_type"], "cisco_xe")
        self.assertEqual(rows[0]["group"], "acceso")
        self.assertEqual({n for n, _ in skipped}, {"sin-ip", "raro"})

    def test_csv_loads_in_netkit(self):
        from backup_configs import load_inventory
        rows, skipped = ns.export_inventory(self.nb)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "inventory.csv"
            ns.write_inventory(rows, skipped, p, "http://nb")
            devs = load_inventory(str(p))
            self.assertEqual(len(devs), 2)
            self.assertIn("# omitido: sin-ip", p.read_text())

    def test_filter_role(self):
        rows, _ = ns.export_inventory(self.nb, role="acceso")
        self.assertEqual([r["name"] for r in rows], ["exos1"])


ROWS = [{"name": "r-cisco", "host": "172.30.31.15", "device_type": "cisco_xe", "model": "IOL",
         "version": "17.18.2", "serial": "ABC123", "status": "OK"},
        {"name": "exos1", "host": "172.30.31.11", "device_type": "extreme_exos", "model": "EXOS-VM",
         "version": "32.7.2.19", "serial": "SIM-1", "status": "OK"}]


class TestImport(unittest.TestCase):
    def setUp(self):
        self.nb = FakeNB()
        self.nb.db["/dcim/sites/"] = [{"id": 900, "slug": "lab", "name": "Lab"}]
        self.nb.db["/dcim/devices/"] = [nb_device(1, "r-cisco", "172.30.31.15/24", "Cisco IOS XE", serial="OLD")]

    def test_dry_run_touches_nothing(self):
        plan = ns.import_inventory(self.nb, ROWS, site="lab", create=True, apply=False, inv_date="2027-01-20")
        self.assertEqual(self.nb.calls, [])
        self.assertEqual(plan.counts["actualizar"], 1)
        self.assertEqual(plan.counts["crear"], 1)
        text = "\n".join(plan.lines)
        self.assertIn("serie OLD → ABC123", text)
        self.assertIn("fabricante Extreme Networks", text)

    def test_without_create_skips_new(self):
        plan = ns.import_inventory(self.nb, ROWS, apply=False)
        self.assertEqual(plan.counts["omitir"], 1)

    def test_apply_updates_and_creates(self):
        ns.import_inventory(self.nb, ROWS, site="lab", create=True, apply=True, inv_date="2027-01-20",
                            backups={"exos1": "2027-01-19"})
        r = self.nb.first("/dcim/devices/", name="r-cisco")
        self.assertEqual(r["serial"], "ABC123")
        self.assertEqual(r["custom_fields"]["netkit_version"], "17.18.2")
        e = self.nb.first("/dcim/devices/", name="exos1")
        self.assertEqual(e["site"], 900)
        self.assertEqual(e["custom_fields"]["netkit_last_backup"], "2027-01-19")
        ip = self.nb.first("/ipam/ip-addresses/", address="172.30.31.11")
        self.assertEqual(ip["address"], "172.30.31.11/32")
        self.assertEqual(e["primary_ip4"], ip["id"])
        self.assertEqual(len(self.nb.db["/dcim/manufacturers/"]), 1)

    def test_second_run_no_changes(self):
        ns.import_inventory(self.nb, ROWS, site="lab", create=True, apply=True, inv_date="2027-01-20")
        n = len(self.nb.calls)
        plan = ns.import_inventory(self.nb, ROWS, site="lab", create=True, apply=True, inv_date="2027-01-20")
        self.assertEqual(plan.counts["igual"], 2)
        self.assertEqual(len(self.nb.calls), n)

    def test_missing_site(self):
        with self.assertRaises(ns.NetBoxError):
            ns.import_inventory(self.nb, ROWS, site="no-existe", create=True)

    def test_without_custom_fields_only_serial(self):
        ns.import_inventory(self.nb, ROWS[:1], apply=True, has_cf=False)
        self.assertEqual(self.nb.calls[-1][2], {"serial": "ABC123"})

    def test_backups_and_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            for d in ("2027-01-18", "2027-01-19"):
                (Path(tmp) / d).mkdir()
                (Path(tmp) / d / "exos1.cfg").write_text("x")
            (Path(tmp) / "2027-01-18" / "r-cisco.cfg").write_text("x")
            self.assertEqual(ns.last_backups(tmp), {"exos1": "2027-01-19", "r-cisco": "2027-01-18"})
        self.assertEqual(ns.inventory_date("inventario/2027-01-20/inventario.csv"), "2027-01-20")


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.server.auth.append(self.headers.get("Authorization"))
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/api/status/":
            body = {"netbox-version": "4.2.0"}
        elif u.path == "/api/dcim/devices/":
            off = int(q.get("offset", ["0"])[0])
            items = [nb_device(i, f"sw{i:02}", f"10.0.0.{i}/24", "Cisco IOS XE") for i in range(off + 1, off + 3)]
            nxt = f"http://127.0.0.1:{self.server.server_port}/api/dcim/devices/?offset={off + 2}" if off < 2 else None
            body = {"count": 4, "next": nxt, "results": items}
        else:
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b'{"detail":"no"}')
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)


class TestHttpClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.srv.auth = []
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.nb = ns.NetBox(f"http://127.0.0.1:{cls.srv.server_port}", "TOKEN123")

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_pagination_and_token(self):
        self.assertEqual(self.nb.version(), "4.2.0")
        devs = self.nb.all("/dcim/devices/")
        self.assertEqual([d["name"] for d in devs], ["sw01", "sw02", "sw03", "sw04"])
        self.assertTrue(all(a == "Token TOKEN123" for a in self.srv.auth))

    def test_auth_header_v1_v2(self):
        self.assertEqual(ns.NetBox("http://x", "abc123").auth_header(), "Token abc123")
        self.assertEqual(ns.NetBox("http://x", "nbt_k1.s3cr3t").auth_header(), "Bearer nbt_k1.s3cr3t")

    def test_403_message(self):
        with self.assertRaises(ns.NetBoxError) as cm:
            self.nb.get("/extras/custom-fields/")
        self.assertIn("sin permiso", str(cm.exception))

    def test_export_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "inv.csv"
            os.environ["NETBOX_TOKEN"] = "TOKEN123"
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = ns.main(["--url", f"http://127.0.0.1:{self.srv.server_port}", "exportar", "-o", str(out)])
            finally:
                os.environ.pop("NETBOX_TOKEN", None)
            self.assertEqual(rc, 0)
            rows = list(csv.DictReader(l for l in out.open() if not l.startswith("#")))
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[0]["device_type"], "cisco_xe")


if __name__ == "__main__":
    unittest.main()
