"""Closed T3 and Git payload. Nothing from the page enters the guest program."""
import zlib

from .ardia_access import sha

GUEST = rb'''"""Run only the adapter's pinned script and display its original stdout on the VM."""
import hashlib
from pathlib import Path
import subprocess

def display(raw, key):
    packet = len(raw).to_bytes(2, "big") + raw + hashlib.sha256(key + raw).digest()
    if len(packet) > 432:
        raise ValueError()
    bits = "".join(format(x, "08b") for x in packet.ljust(432, b"\0"))
    rows = ["1"*112, "1100"*28] + ["10"+bits[i:i+108]+"01" for i in range(0, len(bits), 108)]
    rows += ["0011"*28, "1"*112]
    print("\033[2J\033[H", end="")
    for row in rows:
        print("".join("\033[47m " if b == "1" else "\033[40m " for b in row)+"\033[0m")
    print("FLEET END", flush=True)


def run(body, key):
    exe=Path("/workspace/.fleet-t3-0.1.16/t3")
    if not (exe.resolve()==exe and hashlib.sha256(exe.read_bytes()).hexdigest()=="2b1bf68473172390ea36885fb73cb5ef1c93e1d5f8d6afcfc380ae607a1f3957"):
        display(b"T3 pin refused", key)
        return
    result=subprocess.run(["/bin/bash","--noprofile","--norc","-s"],cwd="/tmp",input=body,
                          capture_output=True,timeout=125,env={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"})
    raw=result.stdout.rstrip(b"\n")
    if not ((raw.startswith(b"FLEET_PREP ") and result.returncode==0) or
            (raw.startswith(b"FLEET_FAIL ") and result.returncode!=0)):
        raw=b"missing output exit="+str(result.returncode).encode()
    display(raw,key)
'''


def payload(body, seed):
    code = GUEST + b"\nrun(" + repr(body).encode() + b"," + repr(seed).encode() + b")\n"
    blob = zlib.compress(code, 9)
    text = blob.hex()
    lines = [text[i:i + 3600] for i in range(0, len(text), 3600)]
    source = 'input("X"*72)' + '+input()' * (len(lines) - 1)
    command = ("unset CPA_POOL_KEY; umask 077; env -i /usr/bin/python3 -IB -c '"
               f'import hashlib,zlib;b=bytes.fromhex({source});assert hashlib.sha256(b).hexdigest()=="{sha(blob)}";'
               "exec(zlib.decompress(b))'")
    if len(command) >= 370:
        raise ValueError()
    return dict(command=command, lines=lines)
