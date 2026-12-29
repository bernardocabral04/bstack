"""Envia a utilização e a pressão desta máquina ao serviço privado, sem histórico."""

import argparse
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import time
from urllib.parse import urlsplit
from xml.parsers.expat import ExpatError


ICONS = ("server", "cloud", "linux", "desktop", "laptop", "mac-mini", "mac-studio")


def linux_info(path):
    try:
        return Path(path).read_text(errors="replace").strip().lower()
    except OSError:
        return ""


def detect_icon():
    # Só o tipo segue na amostra. A deteção corre uma vez, no arranque.
    if sys.platform == "darwin":
        product = mac_command("/usr/sbin/ioreg", "-rd1", "-n", "product")
        match = re.search(r'"product-name"\s*=\s*<"([^"]+)"', product)
        model = match[1] if match else mac_command("/usr/sbin/sysctl", "-n", "hw.model")
        model = model.lower().replace(" ", "")
        for prefix, icon in (("macbook", "laptop"), ("macmini", "mac-mini"), ("macstudio", "mac-studio"),
                             ("macpro", "mac-studio"), ("virtualmac", "cloud")):
            if model.startswith(prefix):
                return icon
        return "desktop"

    if "microsoft" in linux_info("/proc/sys/kernel/osrelease"):
        return "linux"
    dmi = "/sys/class/dmi/id/"
    model = linux_info(dmi + "sys_vendor") + " " + linux_info(dmi + "product_name")
    if re.search(r"qemu|kvm|vmware|virtualbox|virtual machine|amazon ec2|google compute engine", model):
        return "cloud"
    chassis = linux_info(dmi + "chassis_type")
    if chassis in ("8", "9", "10", "14", "31", "32"):
        return "laptop"
    if chassis in ("17", "23", "28", "29"):
        return "server"
    if chassis in ("3", "4", "5", "6", "7", "13", "15", "16"):
        return "desktop"
    if chassis == "35":
        return "mac-mini"
    return "linux"


def machine_icon(config):
    if "icon" not in config:
        return detect_icon()
    if config["icon"] not in ICONS:
        raise ValueError("Ícone inválido. Escolhe " + ", ".join(ICONS) + ".")
    return config["icon"]


def linux_cpu(line):
    # Os dois campos guest já entram em user e nice.
    ticks = [int(x) for x in line.split()[1:9]]
    return sum(ticks), sum(ticks[3:5])


def cpu_delta(before, after):
    total = after[0] - before[0]
    idle = after[1] - before[1]
    if total > 0 and 0 <= idle <= total:
        return {"cpuPercent": round(100 * (total - idle) / total, 2)}
    return {}


def linux_memory(text):
    fields = r"^(MemTotal|MemAvailable|SwapTotal|SwapFree):\s+(\d+) kB"
    values = {k: int(v) * 1024 for k, v in re.findall(fields, text, re.M)}
    sample = {}
    total, available = values.get("MemTotal"), values.get("MemAvailable")
    if total and available is not None and available <= total:
        sample.update(usedMemoryBytes=total - available, totalMemoryBytes=total)
    total, free = values.get("SwapTotal"), values.get("SwapFree")
    if total is not None and free is not None and free <= total:
        sample.update(usedSwapBytes=total - free, totalSwapBytes=total)
    return sample


def linux_pressure(text):
    # PSI some: houve pelo menos uma tarefa à espera deste recurso.
    match = re.search(r"^some\s+avg10=([0-9.]+)", text, re.M)
    return float(match[1]) if match else None


def linux_network(text):
    result = {}
    for line in text.splitlines():
        name, _, data = line.partition(":")
        fields = data.split()
        name = name.strip()
        if len(fields) >= 16 and re.fullmatch(r"(?:eth|en|wl|ww|em|ib|usb)[A-Za-z0-9_-]+", name):
            result[name] = (int(fields[0]), int(fields[8]))
    return result


def mac_network(text):
    lines = text.splitlines()
    result = {}
    if not lines:
        return result
    header = lines[0].split()
    if "Ibytes" not in header or "Obytes" not in header:
        return result
    for line in lines[1:]:
        fields = line.split()
        if len(fields) < len(header) or not re.fullmatch(r"en\d+", fields[0]) or not fields[2].startswith("<Link#"):
            continue
        rx, tx = fields[header.index("Ibytes")], fields[header.index("Obytes")]
        if rx.isdecimal() and tx.isdecimal():
            result[fields[0]] = (int(rx), int(tx))
    return result


def disk_space():
    try:
        usage = shutil.disk_usage("/")
    except OSError:
        return {}
    if not (0 <= usage.free <= usage.total and usage.total > 0):
        return {}
    return {"freeDiskBytes": usage.free, "totalDiskBytes": usage.total}


def linux_disks(root=Path("/sys/block")):
    # Só discos inteiros com dispositivo associado. Exclui partições, loop, dm e RAID lógico.
    result = {}
    for disk in root.glob("*/device"):
        try:
            fields = (disk.parent / "stat").read_text().split()
            # O kernel conta setores de 512 bytes, mesmo nos discos de 4 KiB.
            result[disk.parent.name] = (int(fields[2]) * 512, int(fields[6]) * 512)
        except (OSError, ValueError, IndexError):
            continue
    return result


def mac_disks():
    # As velocidades continuam disponíveis mesmo num driver sem tempos de I/O.
    transfers, timings = {}, {}
    raw = mac_command("/usr/sbin/ioreg", "-a", "-r", "-l", "-c", "IOBlockStorageDevice", "-d", "2")
    if not raw:
        return transfers, timings
    try:
        devices = plistlib.loads(raw.encode())
    except (ValueError, plistlib.InvalidFileException, ExpatError):
        return transfers, timings
    for device in devices:
        if device.get("Protocol Characteristics", {}).get("Physical Interconnect") == "Virtual Interface":
            continue
        for driver in device.get("IORegistryEntryChildren", []):
            stats = driver.get("Statistics", {})
            identifier = driver.get("IORegistryEntryID")
            read, written = stats.get("Bytes (Read)"), stats.get("Bytes (Write)")
            if identifier is not None and type(read) is int and type(written) is int:
                transfers[identifier] = (read, written)
                counters = tuple(stats.get(f"{field} ({direction})")
                                 for field in ("Operations", "Total Time") for direction in ("Read", "Write"))
                if all(type(value) is int and value >= 0 for value in counters):
                    timings[identifier] = counters
    return transfers, timings


DISK_RATES = ("diskReadBytesPerSecond", "diskWriteBytesPerSecond")


def counter_deltas(before, after):
    # Um dispositivo novo, removido ou com contadores reiniciados não entra na soma.
    for name in before.keys() & after.keys():
        delta = tuple(a - b for a, b in zip(after[name], before[name]))
        if all(value >= 0 for value in delta):
            yield delta


def rates(before, after, seconds, keys=("receivedBytesPerSecond", "sentBytesPerSecond")):
    deltas = list(counter_deltas(before, after))
    if seconds <= 0 or not deltas:
        return {}
    return {key: round(sum(delta[i] for delta in deltas) / seconds, 1)
            for i, key in enumerate(keys)}


def mac_cpu(text):
    # iostat -d -C -n 0 só devolve CPU. A primeira linha cobre todo o tempo
    # desde o arranque, a segunda cobre o último segundo.
    lines = [line.split() for line in text.splitlines() if line.strip()]
    if len(lines) != 4 or lines[1] != ["us", "sy", "id"]:
        return {}
    for fields in lines[2:]:
        if len(fields) != 3 or not all(n.isdecimal() and int(n) <= 100 for n in fields):
            return {}
    return {"cpuPercent": 100 - int(lines[-1][2])}


def mac_cpu_pressure(usage):
    # A carga média demora a descer depois de um pico. Exige também CPU ocupada agora.
    cores = os.cpu_count()
    if not cores or usage is None:
        return {}
    try:
        load = os.getloadavg()[0] / cores
    except OSError:
        return {}
    if usage >= 95 and load >= 1.5:
        level = "critical"
    elif usage >= 80 and load >= 1:
        level = "warning"
    else:
        level = "normal"
    return {"cpuPressureEstimate": level}


def mac_disk_pressure(before, after):
    # IOBlockStorageDriver mede o tempo total em nanossegundos. Cada operação
    # pesa o mesmo, mesmo quando os discos têm débitos muito diferentes.
    deltas = list(counter_deltas(before, after))
    if not deltas:
        return {}
    reads, writes, read_ns, write_ns = map(sum, zip(*deltas))
    operations = reads + writes
    elapsed = read_ns + write_ns
    if operations == 0:
        return {"diskPressureEstimate": "normal"} if elapsed == 0 else {}
    if elapsed == 0:
        return {}
    average_ms = elapsed / operations / 1_000_000
    level = "critical" if average_ms >= 50 else "warning" if average_ms >= 10 else "normal"
    return {"diskPressureEstimate": level}


def mac_memory(total, text):
    page = re.search(r"page size of (\d+) bytes", text)
    counters = {name: int(n) for name, n in re.findall(r"^([^:\n]+):\s+(\d+)", text, re.M)}
    # Estimativa da memória física ocupada, descontando páginas recuperáveis.
    keys = ("Pages active", "Pages wired down", "Pages occupied by compressor")
    if not page or not all(k in counters for k in keys):
        return {}
    count = sum(counters[k] for k in keys) - counters.get("Pages purgeable", 0)
    return {"usedMemoryBytes": min(total, max(0, count) * int(page[1])), "totalMemoryBytes": total}


def mac_swap(raw):
    # xsw_usage de sys/sysctl.h. O formato binário conserva a precisão em bytes.
    try:
        total, _, used, _, _ = struct.unpack("=QQQII", raw)
    except struct.error:
        return {}
    if used > total:
        return {}
    return {"usedSwapBytes": used, "totalSwapBytes": total}


def mac_command(*args, binary=False):
    try:
        return subprocess.check_output(args, timeout=6, text=not binary, env={**os.environ, "LC_ALL": "C"},
                                       stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return b"" if binary else ""


def mac_sample():
    disks, timings = mac_disks()
    disk_start = time.monotonic()
    before = mac_network(mac_command("/usr/sbin/netstat", "-ibn"))
    start = time.monotonic()
    sample = mac_cpu(mac_command("/usr/sbin/iostat", "-d", "-C", "-n", "0", "-c", "2", "-w", "1"))
    after = mac_network(mac_command("/usr/sbin/netstat", "-ibn"))
    sample.update(rates(before, after, time.monotonic() - start))
    disks_after, timings_after = mac_disks()
    sample.update(rates(disks, disks_after, time.monotonic() - disk_start, DISK_RATES))
    sample.update(mac_cpu_pressure(sample.get("cpuPercent")))
    sample.update(mac_disk_pressure(timings, timings_after))
    sample.update(disk_space())
    total = mac_command("/usr/sbin/sysctl", "-n", "hw.memsize").strip()
    if total.isdecimal():
        sample.update(mac_memory(int(total), mac_command("/usr/bin/vm_stat")))
    sample.update(mac_swap(mac_command("/usr/sbin/sysctl", "-b", "vm.swapusage", binary=True)))
    level = mac_command("/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level").strip()
    if level in ("1", "2", "4"):
        sample["memoryPressure"] = {"1": "normal", "2": "warning", "4": "critical"}[level]
    return sample


def linux_sample():
    def ticks():
        with open("/proc/stat", encoding="ascii") as file:
            return linux_cpu(file.readline())

    def interfaces():
        return linux_network(Path("/proc/net/dev").read_text())

    start = time.monotonic()
    cpu, network, disks = ticks(), interfaces(), linux_disks()
    time.sleep(1)
    sample = cpu_delta(cpu, ticks())
    sample.update(rates(network, interfaces(), time.monotonic() - start))
    sample.update(rates(disks, linux_disks(), time.monotonic() - start, DISK_RATES))
    sample.update(disk_space())
    sample.update(linux_memory(Path("/proc/meminfo").read_text()))
    for resource, label in (("cpu", "cpu"), ("memory", "memory"), ("io", "disk")):
        try:
            value = linux_pressure(Path("/proc/pressure", resource).read_text())
        except OSError:
            continue
        if value is not None:
            sample[label + "PressurePercent"] = value
    return sample


def send(config, sample):
    url = urlsplit(config["origin"])
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or url.path not in ("", "/") or url.query or url.fragment or url.port == 0):
        raise ValueError("Origem HTTPS inválida.")
    connection = HTTPSConnection(url.hostname, url.port, timeout=8)
    try:
        body = json.dumps({**sample, "icon": config["icon"]}, allow_nan=False).encode()
        connection.request("POST", "/v1/sample", body,
                           {"Authorization": "Bearer " + config["token"], "Content-Type": "application/json"})
        return connection.getresponse().status == 204
    finally:
        connection.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    if args.config.stat().st_mode & 0o077:
        parser.error("Restringe a leitura da configuração ao proprietário (chmod 600).")
    config = json.loads(args.config.read_bytes())
    if sys.platform not in ("darwin", "linux"):
        parser.error("Este emissor requer macOS ou Linux.")
    try:
        config["icon"] = machine_icon(config)
    except ValueError as error:
        parser.error(str(error))
    sample_machine = mac_sample if sys.platform == "darwin" else linux_sample
    while True:
        started = time.monotonic()
        try:
            sample = sample_machine()
            ok = bool(sample) and send(config, sample)
        except (OSError, HTTPException, ValueError):
            ok = False
        if not ok:
            print("Não foi possível enviar a amostra.", file=sys.stderr)
        time.sleep(max(1, 15 - (time.monotonic() - started)))
