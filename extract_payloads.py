from pathlib import Path
from packet import Packet
from portnum import PortNum

PACKET_SOURCE = Path("packetlog.txt")
PAYLOAD_DEST = Path("combined_payloads.bytes")

def packets_from_file(path: Path) -> list[Packet]:
    print(f"Reading packet data from {path}")
    source_lines = path.read_text().splitlines()
    parsed = [Packet.from_hex(d) for d in source_lines]
    print(f"Read {len(parsed):,} packets from file.")
    return parsed

def all_bytes_once() -> bytearray:
    chars = bytearray()
    for i in range(0xFF):
        chars.append(i)
    return chars


def run():
    packets = packets_from_file(PACKET_SOURCE)
    payloads = [p.payload for p in packets if p.portnum == PortNum.TEXT_MESSAGE]
    combined = b"".join(payloads) + all_bytes_once()
    PAYLOAD_DEST.write_bytes(combined)
    print(f"Wrote {len(combined)/1024:,.1f}KB to {PAYLOAD_DEST}")

if __name__ == "__main__":
    run()

