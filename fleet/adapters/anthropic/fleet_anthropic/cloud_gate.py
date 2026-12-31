"""The door of this machine's T3 for the owner's cloud machines. `cloud_gate.py ADDRESS PORT TAG`, runs until stopped.

T3 listens on loopback only. A visitor is let in when the private network says that its address belongs to a machine with
TAG. The rules of that network already let nothing else reach this port. Standard library only.
"""
import asyncio
import json
import sys
import time

KNOWN = {}


async def tagged(address, tag):
    until, answer = KNOWN.get(address, (0, False))
    if time.monotonic() < until:
        return answer
    asked = await asyncio.create_subprocess_exec("tailscale", "whois", "--json", address, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    said, _ = await asyncio.wait_for(asked.communicate(), 10)
    try:
        answer = tag in (json.loads(said)["Node"].get("Tags") or [])
    except (ValueError, KeyError, TypeError):
        answer = False
    KNOWN[address] = (time.monotonic() + 30, answer)
    return answer


async def copy(source, target):
    try:
        while data := await source.read(65536):
            target.write(data)
            await target.drain()
    except OSError:
        pass
    finally:
        target.close()


async def main(address, port, tag):
    async def visit(reader, writer):
        try:
            if not await tagged(writer.get_extra_info("peername")[0], tag):
                return writer.close()
            near, far = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", 3773), 5)
        except (OSError, asyncio.TimeoutError):
            return writer.close()
        await asyncio.gather(copy(reader, far), copy(near, writer))

    while True:
        try:
            async with await asyncio.start_server(visit, address, int(port)) as server:
                await server.serve_forever()
        except OSError:
            # The network may start later, or come back after sleep.
            await asyncio.sleep(15)


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:4]))
