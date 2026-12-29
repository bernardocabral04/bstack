"""Só ficheiros temporários, respostas fictícias e pedidos em memória."""

from email.message import Message
import io
import json
from pathlib import Path
import plistlib
import runpy
import shutil
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]


class MonitoringTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        scripts = home / "repo" / "monitoring"
        shutil.copytree(ROOT / "monitoring", scripts)
        self.collector = runpy.run_path(str(scripts / "collector.py"))
        self.sender = runpy.run_path(str(scripts / "sender.py"))
        self.configure = runpy.run_path(str(scripts / "configure.py"))
        self.folder = home / "private"
        self.reader = "viewer@example.com"
        # Nunca se cria um segredo de utilização real nos testes.
        with patch("secrets.token_urlsafe", side_effect=["fake-one", "fake-two"]):
            self.configure["generate"](self.folder, "https://example.org", [self.reader], ["first", "second"])
        self.config = json.loads((self.folder / "collector.json").read_bytes())
        self.now = 0
        self.service = self.collector["Collector"](self.config, clock=lambda: self.now)

    def request(self, method, path, headers, body=b""):
        handler_type = self.collector["Handler"]
        handler = object.__new__(handler_type)
        handler.server = SimpleNamespace(collector=self.service)
        handler.headers = Message()
        handler.path = path
        handler.rfile = io.BytesIO(body)
        for key, value in headers.items():
            handler.headers[key] = value
        results = []
        handler.reply = lambda status, data=None: results.append((status, data))
        getattr(handler, "do_" + method)()
        return results[0]

    def submit(self, body, token="fake-one"):
        headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
                   "Content-Length": str(len(body))}
        return self.request("POST", "/v1/sample", headers, body)[0]

    def test_only_trusted_reader_sees_inventory_and_never_secrets(self):
        self.assertEqual(self.request("GET", "/v1/resources", {})[0], 403)
        self.assertEqual(self.request("GET", "/v1/resources", {"Tailscale-User-Login": "b@example.org"})[0], 403)
        status, data = self.request("GET", "/v1/resources", {"Tailscale-User-Login": self.reader})
        self.assertEqual(status, 200)
        self.assertEqual(data, {"machines": [{"id": name, "name": name} for name in ("first", "second")]})
        self.assertNotIn("fake-one", json.dumps(self.config))
        self.assertEqual((self.folder / "sender-first.json").stat().st_mode & 0o777, 0o600)

    def test_sender_can_only_update_its_own_machine(self):
        self.assertEqual(self.submit(b'{"cpuPercent":50}', "wrong"), 403)
        self.assertEqual(self.submit(b'{"id":"second","cpuPercent":50}'), 400)
        self.assertEqual(self.submit(b'{"cpuPercent":50}'), 204)
        self.assertEqual(self.submit(b'{"cpuPercent":85}', "fake-two"), 204)
        self.now = 20
        self.assertEqual(self.submit(b'{"cpuPercent":0}'), 204)
        self.now = 45
        first, second = self.service.snapshot()["machines"]
        self.assertEqual(first["cpuPercent"], 0)
        self.assertEqual(first["ageSeconds"], 25)
        self.assertNotIn("cpuPercent", second)
        self.assertEqual(second["ageSeconds"], 45)

    def test_sender_icon_reaches_only_its_machine_and_survives_expiry(self):
        config = json.loads((self.folder / "sender-first.json").read_bytes())
        send = self.sender["send"]
        with patch.dict(send.__globals__, HTTPSConnection=self.connection):
            for icon in ("server", "cloud", "linux", "desktop", "laptop", "mac-mini", "mac-studio"):
                config["icon"] = self.sender["machine_icon"]({"icon": icon})
                send(config, {"cpuPercent": 1})
                self.assertEqual(self.submit(self.sent[2]), 204)
                first, second = self.service.snapshot()["machines"]
                self.assertEqual(first["icon"], icon)
                self.assertNotIn("icon", second)
        self.now = 45
        self.assertEqual(self.service.snapshot()["machines"][0],
                         {"id": "first", "name": "first", "icon": "mac-studio", "ageSeconds": 45})
        self.assertEqual(self.submit(b'{"cpuPercent":0}'), 204)
        self.assertNotIn("icon", self.service.snapshot()["machines"][0])

    def test_invalid_icon_or_icon_without_measurement(self):
        self.assertEqual(self.submit(b'{"icon":"desktop"}'), 400)
        for icon in ("clock", "", None, [], 12):
            with self.assertRaises(ValueError):
                self.sender["machine_icon"]({"icon": icon})
            self.assertEqual(self.submit(json.dumps({"icon": icon, "cpuPercent": 7}).encode()), 400)

    def test_detection_without_explicit_icon(self):
        choose = self.sender["machine_icon"]
        with patch.dict(choose.__globals__, sys=SimpleNamespace(platform="darwin")):
            for model, expected in (("MacBook Pro", "laptop"), ("Mac mini", "mac-mini"),
                                    ("Mac Studio", "mac-studio"), ("iMac", "desktop")):
                with patch.dict(choose.__globals__, mac_command=lambda *args: f'"product-name" = <"{model}">'):
                    self.assertEqual(choose({}), expected)
                    self.assertEqual(choose({"icon": "server"}), "server")
        with patch.dict(choose.__globals__, sys=SimpleNamespace(platform="linux")):
            for chassis, model, release, expected in (
                ("3", "", "", "desktop"), ("9", "", "", "laptop"), ("23", "", "", "server"),
                ("3", "qemu", "", "cloud"), ("3", "virtual machine", "microsoft", "linux"),
                ("", "", "", "linux")
            ):
                fields = {"chassis_type": chassis, "product_name": model, "osrelease": release}
                with patch.dict(choose.__globals__, linux_info=lambda path: fields.get(Path(path).name, "")):
                    self.assertEqual(choose({}), expected)

    def test_bad_values_and_oversized_bodies_are_rejected(self):
        for body in (b'{', b'{}', b'{"cpuPercent":true}', b'{"cpuPercent":NaN}', b'{"totalMemoryBytes":1}',
                     b'{"diskPressurePercent":101}', b'{"sentBytesPerSecond":-2}', b'{"memoryPressure":"ok"}'):
            self.assertEqual(self.submit(body), 400)
        self.assertEqual(self.submit(b"x" * 4097), 413)
        self.assertEqual(self.request("GET", "/v1/sample", {})[0], 404)

    def test_embedded_fixture_is_compatible_with_the_collector(self):
        data = json.loads((ROOT / "monitoring/tests/sample-resources.json").read_bytes())
        for row in data["machines"]:
            metrics = {k: v for k, v in row.items() if k not in ("id", "name", "ageSeconds")}
            if metrics.keys() - {"icon"}:
                self.assertEqual(self.submit(json.dumps(metrics).encode()), 204)
                saved = self.service.snapshot()["machines"][0]
                self.assertEqual({k: saved[k] for k in metrics}, metrics)

    def test_linux_cpu_memory_and_pressure(self):
        ticks = self.sender["linux_cpu"]("cpu  10 5 5 60 10 0 0 10 2 3")
        self.assertEqual(self.sender["cpu_delta"]((0, 0), ticks), {"cpuPercent": 30})
        self.assertEqual(self.sender["linux_memory"]("MemTotal:  100 kB\nMemAvailable:  15 kB")["usedMemoryBytes"], 85 * 1024)
        self.assertEqual(self.sender["linux_pressure"]("some avg10=2.75 avg60=4.2\nfull avg10=1.0"), 2.75)
        self.assertIsNone(self.sender["linux_pressure"]("full avg10=3.0"))

    def test_linux_swap_is_independent_of_ram(self):
        memory = self.sender["linux_memory"]
        ram = "MemTotal:  100 kB\nMemAvailable:  15 kB\n"
        result = memory(ram + "SwapTotal:  50 kB\nSwapFree:  20 kB")
        self.assertEqual(result["usedMemoryBytes"], 85 * 1024)
        self.assertEqual(result["usedSwapBytes"], 30 * 1024)
        self.assertEqual(result["totalSwapBytes"], 50 * 1024)
        self.assertEqual(memory("SwapTotal: 0 kB\nSwapFree: 0 kB"), {"usedSwapBytes": 0, "totalSwapBytes": 0})
        self.assertEqual(memory(ram + "SwapTotal: 0 kB\nSwapFree: 5 kB"), memory(ram))
        self.assertEqual(memory(ram + "SwapTotal: 50 kB"), memory(ram))

    def test_mac_swap_and_invalid_snapshots(self):
        swap = self.sender["mac_swap"]
        self.assertEqual(swap(struct.pack("=QQQII", 4096, 3072, 1024, 4096, 1)),
                         {"usedSwapBytes": 1024, "totalSwapBytes": 4096})
        self.assertEqual(swap(bytes(32)), {"usedSwapBytes": 0, "totalSwapBytes": 0})
        self.assertEqual(swap(struct.pack("=QQQII", 1, 0, 2, 4096, 1)), {})
        self.assertEqual(swap(b""), {})

    def test_swap_can_be_unallocated_but_must_be_a_valid_pair(self):
        self.assertEqual(self.submit(b'{"usedSwapBytes":0,"totalSwapBytes":0}'), 204)
        self.assertEqual(self.service.snapshot()["machines"][0]["totalSwapBytes"], 0)
        for invalid in ({"usedSwapBytes": 1}, {"totalSwapBytes": 0}, {"usedSwapBytes": 1, "totalSwapBytes": 0},
                        {"usedSwapBytes": False, "totalSwapBytes": 10}, {"usedSwapBytes": -1, "totalSwapBytes": 1},
                        {"usedSwapBytes": 1, "totalSwapBytes": 2**64}, {"usedMemoryBytes": 0, "totalMemoryBytes": 0}):
            self.assertEqual(self.submit(json.dumps(invalid).encode()), 400)

    def test_disk_capacity_and_rates_are_independent_and_expire(self):
        with patch("shutil.disk_usage", return_value=SimpleNamespace(free=0, total=100)):
            capacity = self.sender["disk_space"]()
        self.assertEqual(capacity, {"freeDiskBytes": 0, "totalDiskBytes": 100})
        with patch("shutil.disk_usage", side_effect=OSError):
            self.assertEqual(self.sender["disk_space"](), {})
        self.assertEqual(self.submit(json.dumps(capacity).encode()), 204)
        self.assertEqual(self.submit(b'{"diskReadBytesPerSecond":0,"diskWriteBytesPerSecond":1.5}'), 204)
        first = self.service.snapshot()["machines"][0]
        self.assertNotIn("freeDiskBytes", first)
        self.assertEqual(first["diskReadBytesPerSecond"], 0)
        self.now = 45
        self.assertNotIn("diskWriteBytesPerSecond", self.service.snapshot()["machines"][0])
        for invalid in ({"freeDiskBytes": 7}, {"totalDiskBytes": 9}, {"freeDiskBytes": 0, "totalDiskBytes": 0},
                        {"freeDiskBytes": 11, "totalDiskBytes": 10}, {"freeDiskBytes": True, "totalDiskBytes": 10},
                        {"diskReadBytesPerSecond": -1}, {"diskWriteBytesPerSecond": 1e16}):
            self.assertEqual(self.submit(json.dumps(invalid).encode()), 400)

    def test_linux_whole_disks_and_rates(self):
        root = self.folder / "block"
        for name in ("nvme0n1", "nvme1n1", "loop0", "dm-0", "nvme0n1/nvme0n1p1"):
            disk = root / name
            disk.mkdir(parents=True)
            if name.startswith("nvme"):
                (disk / "device").mkdir()
            (disk / "stat").write_text("1 2 3 4 5 6 7 8 9 10 11")
        disks = self.sender["linux_disks"](root)
        self.assertEqual(disks, {"nvme0n1": (1536, 3584), "nvme1n1": (1536, 3584)})
        after = {"nvme0n1": (2048, 4608), "nvme1n1": (3072, 4096), "sdc": (9999, 9999)}
        rates = self.sender["rates"]
        keys = self.sender["DISK_RATES"]
        self.assertEqual(rates(disks, after, 2, keys), {"diskReadBytesPerSecond": 1024, "diskWriteBytesPerSecond": 768})
        self.assertEqual(rates(disks, {"nvme0n1": (1, 2)}, 1, keys), {})
        self.assertEqual(rates(disks, after, 0, keys), {})

    def test_mac_disk_images_are_not_counted_twice(self):
        def device(link, key):
            return {"Protocol Characteristics": {"Physical Interconnect": link},
                    "IORegistryEntryChildren": [{"IORegistryEntryID": key,
                                                 "Statistics": {"Bytes (Read)": 123, "Bytes (Write)": 456}}]}
        read = self.sender["mac_disks"]
        raw = plistlib.dumps([device("Apple Fabric", 1), device("Virtual Interface", 2), {}]).decode()
        with patch.dict(read.__globals__, mac_command=lambda *args: raw):
            self.assertEqual(read(), ({1: (123, 456)}, {}))
        with patch.dict(read.__globals__, mac_command=lambda *args: "<plist>"):
            self.assertEqual(read(), ({}, {}))

    def test_macos_ignores_first_cpu_reading_and_virtual_interfaces(self):
        iostat = "      cpu\n us sy id\n 65 15 20\n"
        self.assertEqual(self.sender["mac_cpu"](iostat + "  3  2 95\n"), {"cpuPercent": 5})
        self.assertEqual(self.sender["mac_cpu"](iostat + "100  0  0\n"), {"cpuPercent": 100})
        self.assertEqual(self.sender["mac_cpu"](iostat), {})
        self.assertEqual(self.sender["mac_cpu"](iostat + "  0  0 101\n"), {})
        vm = ("Mach Virtual Memory Statistics: (page size of 4096 bytes)\nPages active: 3.\n"
              "Pages wired down: 2.\nPages occupied by compressor: 1.\nPages purgeable: 1.")
        self.assertEqual(self.sender["mac_memory"](32768, vm)["usedMemoryBytes"], 20480)
        network = ("Name Mtu Network Address Ipkts Ierrs Ibytes Opkts Oerrs Obytes Coll\n"
                   "en0 1500 <Link#3> - 3 0 1000 2 0 2000 0\nutun1 1500 <Link#4> - 1 0 500 1 0 500 0")
        self.assertEqual(self.sender["mac_network"](network), {"en0": (1000, 2000)})

    def test_cpu_estimate_needs_both_load_and_current_usage(self):
        pressure = self.sender["mac_cpu_pressure"]
        with patch("os.cpu_count", return_value=8):
            for load, usage, expected in ((7.9, 100, "normal"), (20, 79.99, "normal"), (8, 80, "warning"),
                                          (12, 94.99, "warning"), (11.9, 95, "warning"), (12, 95, "critical")):
                with patch("os.getloadavg", return_value=(load, 0, 0)):
                    self.assertEqual(pressure(usage), {"cpuPressureEstimate": expected})
            with patch("os.getloadavg", side_effect=OSError):
                self.assertEqual(pressure(99), {})
            self.assertEqual(pressure(None), {})
        with patch("os.cpu_count", return_value=None):
            self.assertEqual(pressure(99), {})

    def test_disk_estimate_uses_time_per_operation_not_throughput(self):
        pressure = self.sender["mac_disk_pressure"]
        before = {1: (1, 2, 100, 200)}
        for ms, expected in ((9, "normal"), (10, "warning"), (49, "warning"), (50, "critical")):
            after = {1: (2, 4, 100 + 1_000_000 * ms, 200 + 2_000_000 * ms)}
            self.assertEqual(pressure(before, after), {"diskPressureEstimate": expected})
        self.assertEqual(pressure(before, before), {"diskPressureEstimate": "normal"})
        self.assertEqual(pressure(before, {1: (0, 0, 0, 0)}), {})
        self.assertEqual(pressure(before, {1: (2, 2, 100, 200)}), {})
        self.assertEqual(pressure(before, {}), {})

    def test_mac_sample_collects_time_and_operations_from_the_same_snapshots_as_bytes(self):
        def snapshot(n):
            stats = {"Bytes (Read)": 100 * n, "Bytes (Write)": 200 * n, "Operations (Read)": n,
                     "Operations (Write)": 3 * n, "Total Time (Read)": 100_000_000 * n, "Total Time (Write)": 0}
            children = [{"IORegistryEntryID": 1, "Statistics": stats}]
            return plistlib.dumps([{"IORegistryEntryChildren": children}]).decode()
        snapshots = iter([snapshot(1), snapshot(2)])
        sample = self.sender["mac_sample"]
        def command(path, *args, binary=False):
            if binary:
                self.assertEqual(args, ("-b", "vm.swapusage"))
                return struct.pack("=QQQII", 4096, 3072, 1024, 4096, 1)
            if path.endswith("/ioreg"):
                return next(snapshots)
            if path.endswith("/iostat"):
                return "cpu\nus sy id\n65 15 20\n85 10 5"
            return ""
        with patch.dict(sample.__globals__, mac_command=command, disk_space=lambda: {}), \
                patch("os.cpu_count", return_value=4), patch("os.getloadavg", return_value=(6, 0, 0)), \
                patch("time.monotonic", side_effect=[1, 1, 2, 2]):
            result = sample()
        self.assertEqual(result["cpuPressureEstimate"], "critical")
        self.assertEqual(result["diskPressureEstimate"], "warning")
        self.assertEqual(result["diskWriteBytesPerSecond"], 200)
        self.assertEqual(result["usedSwapBytes"], 1024)
        self.assertEqual(self.submit(json.dumps(result).encode()), 204)

    def test_estimates_cannot_overwrite_psi_and_expire_with_the_sample(self):
        for field in ("cpu", "disk"):
            estimate = field + "PressureEstimate"
            for value in ("low", 1, None, False):
                self.assertEqual(self.submit(json.dumps({estimate: value}).encode()), 400)
            both = {estimate: "normal", field + "PressurePercent": 0}
            self.assertEqual(self.submit(json.dumps(both).encode()), 400)
            self.assertEqual(self.submit(json.dumps({estimate: "warning"}).encode()), 204)
            self.assertEqual(self.service.snapshot()["machines"][0][estimate], "warning")
            self.now += 45
            self.assertNotIn(estimate, self.service.snapshot()["machines"][0])

    def test_rates_exclude_tunnels_and_interface_resets(self):
        line = " 100 0 0 0 0 0 0 0 50 0 0 0 0 0 0 0"
        net = self.sender["linux_network"]("eth0:" + line + "\ntailscale0:" + line + "\nlo:" + line)
        self.assertEqual(net, {"eth0": (100, 50)})
        self.assertEqual(self.sender["rates"](net, {"eth0": (0, 0)}, 1), {})
        self.assertEqual(self.sender["rates"](net, {"eth0": (150, 70)}, 2),
                         {"receivedBytesPerSecond": 25, "sentBytesPerSecond": 10})

    def test_sender_uses_https_and_never_follows_a_redirect(self):
        config = json.loads((self.folder / "sender-first.json").read_bytes())
        config["icon"] = "desktop"
        send = self.sender["send"]
        with patch.dict(send.__globals__, HTTPSConnection=self.connection):
            self.assertFalse(send(config, {"cpuPercent": 2}))
            self.assertEqual(self.sent[:2], ("POST", "/v1/sample"))
            self.assertEqual(self.sent[3]["Authorization"], "Bearer fake-one")
            with self.assertRaises(ValueError):
                send(dict(config, origin="http://example.org"), {"cpuPercent": 2})

    def connection(self, host, port, timeout):
        self.assertEqual(host, "example.org")
        return SimpleNamespace(request=lambda *args: setattr(self, "sent", args),
                               getresponse=lambda: SimpleNamespace(status=302), close=lambda: None)
