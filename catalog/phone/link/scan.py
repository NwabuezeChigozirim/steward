"""Find adb on one address: scan.py <address> <first port> <last port>. Prints {"tls": [ports], "plain": [ports],
"other": [ports]}.

It opens each port and sends adb's hello. Wireless debugging answers STLS; a fixed adb port answers AUTH or CNXN;
anything else that accepts the connection is "other", such as the pairing port, which waits for TLS.
No key is sent, so the phone shows no prompt."""

import asyncio
import json
import struct
import sys

CNXN, AUTH, STLS = 0x4E584E43, 0x48545541, 0x534C5453
BANNER = b"host::features=shell_v2,cmd\0"
AT_ONCE = 400


def hello() -> bytes:
    return struct.pack("<6I", CNXN, 0x01000001, 1024 * 1024, len(BANNER), sum(BANNER), CNXN ^ 0xFFFFFFFF) + BANNER


def kind(reply: bytes) -> str | None:
    if len(reply) < 24:
        return None
    command, _, _, _, _, magic = struct.unpack("<6I", reply[:24])
    if magic != command ^ 0xFFFFFFFF:
        return None
    return {STLS: "tls", AUTH: "plain", CNXN: "plain"}.get(command)


async def ask(address: str, port: int, gate: asyncio.Semaphore) -> tuple[int, str | None]:
    async with gate:
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(address, port), 3)
        except (OSError, asyncio.TimeoutError):
            return port, None
        try:
            writer.write(hello())
            return port, kind(await asyncio.wait_for(reader.readexactly(24), 4)) or "other"
        except (OSError, EOFError, asyncio.TimeoutError):
            return port, "other"
        finally:
            writer.close()


async def scan(address: str, first: int, last: int) -> dict[str, list[int]]:
    gate = asyncio.Semaphore(AT_ONCE)
    found: dict[str, list[int]] = {"tls": [], "plain": [], "other": []}
    for port, answer in await asyncio.gather(*(ask(address, p, gate) for p in range(first, last + 1))):
        if answer:
            found[answer].append(port)
    return found


if __name__ == "__main__":
    print(json.dumps(asyncio.run(scan(sys.argv[1], int(sys.argv[2]), int(sys.argv[3])))))
