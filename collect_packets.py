"""
Collect Meshtastic packets from the bayme.sh MQTT broker and append them to
packetlog.txt in the hex format expected by Packet.from_hex().

Packet hex format (matches Packet.from_hex):
  bytes  0- 3 : to       (uint32 big-endian)
  bytes  4- 7 : from_    (uint32 big-endian)
  bytes  8-11 : id       (uint32 big-endian)
  byte  12    : 0x00 padding
  byte  13    : flags    (hop_limit in bits 0-2)
  byte  14    : channel hash (0 if unavailable)
  byte  15    : 0x00 padding
  bytes 16+   : raw protobuf Data payload (portnum varint + field bytes)

Usage:
  python collect_packets.py [--out packetlog.txt] [--count 1000] [--minutes 60]
"""

import argparse
import signal
import struct
import sys
import time
from pathlib import Path

import paho.mqtt.client as mqtt
from meshtastic.protobuf import mqtt_pb2

BROKER = "mqtt.bayme.sh"
PORT = 1883
USERNAME = "meshdev"
PASSWORD = "large4cats"
TOPICS = [
    "msh/US/bayarea/#",
    "msh/US/CA/mrymesh/#",
    "msh/US/CA/sacvalley/#",
]

received = 0
target_count: int | None = None
stop_at: float | None = None
out_path: Path = Path("packetlog.txt")


def packet_to_hex(mesh_packet) -> str | None:
    """Convert a MeshPacket to the hex string format used by Packet.from_hex."""
    # Only keep packets that carry a decoded (unencrypted) Data payload
    if not mesh_packet.HasField("decoded"):
        return None

    data = mesh_packet.decoded

    # Header: 16 bytes
    to_bytes = struct.pack(">I", mesh_packet.to & 0xFFFFFFFF)
    from_bytes = struct.pack(">I", getattr(mesh_packet, "from") & 0xFFFFFFFF)
    id_bytes = struct.pack(">I", mesh_packet.id & 0xFFFFFFFF)
    flags = mesh_packet.hop_limit & 0x07
    header = to_bytes + from_bytes + id_bytes + b"\x00" + bytes([flags]) + b"\x00\x00"

    # Payload: re-encode Data back to protobuf bytes so portnum varint is present
    payload = data.SerializeToString()
    if not payload:
        return None

    return (header + payload).hex()


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code == 0:
        print(f"Connected to {BROKER}")
        for topic in TOPICS:
            client.subscribe(topic)
            print(f"  Subscribed to {topic}")
    else:
        print(f"Connection failed: reason_code={reason_code}", file=sys.stderr)


def on_message(client, userdata, msg):
    global received

    try:
        envelope = mqtt_pb2.ServiceEnvelope()
        envelope.ParseFromString(msg.payload)
        mesh_packet = envelope.packet
    except Exception:
        return  # Not a valid ServiceEnvelope (e.g. JSON status messages)

    hex_str = packet_to_hex(mesh_packet)
    if hex_str is None:
        return

    with open(out_path, "a") as f:
        f.write(hex_str + "\n")

    received += 1
    portnum = mesh_packet.decoded.portnum
    print(f"[{received:6}] portnum={portnum} len={len(bytes.fromhex(hex_str))} topic={msg.topic}")

    should_stop = False
    if target_count is not None and received >= target_count:
        should_stop = True
    if stop_at is not None and time.monotonic() >= stop_at:
        should_stop = True

    if should_stop:
        client.disconnect()


def main():
    global target_count, stop_at, out_path

    parser = argparse.ArgumentParser(description="Collect Meshtastic MQTT packets")
    parser.add_argument("--out", default="packetlog.txt", help="Output file (appended)")
    parser.add_argument("--count", type=int, default=None, help="Stop after N packets")
    parser.add_argument("--minutes", type=float, default=None, help="Stop after N minutes")
    args = parser.parse_args()

    out_path = Path(args.out)
    target_count = args.count
    if args.minutes is not None:
        stop_at = time.monotonic() + args.minutes * 60

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set(USERNAME, PASSWORD)
    client.on_connect = on_connect
    client.on_message = on_message

    def handle_signal(sig, frame):
        print(f"\nStopping. Collected {received} packets.")
        client.disconnect()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    client.connect(BROKER, PORT, keepalive=60)
    client.loop_forever()

    print(f"Done. {received} packets written to {out_path}")


if __name__ == "__main__":
    main()
