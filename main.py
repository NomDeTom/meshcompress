from collections import OrderedDict as ODict

import orjson  # std json gives up too easily
from pathlib import Path
from time import perf_counter as pc
from pprint import pp, pformat  # Keep for debug
from statistics import mean

from packet import Packet
from portnum import PortNum
from compressions import string_compressors
from classes import Measure, Frequency, stat_types
import pandas as pd
from joblib import Parallel, delayed

RUN_MEASURE_COMPRESSIONS = True
RUN_FREQ_ANALYSIS = False

PACKET_SOURCE = Path("packetlog.txt")
COMPRESSION_STATS_PATH = Path("compression_stats.json")
PAYLOAD_FREQ_STATS_PATH = Path("freq_stats.json")

PORTNUM_FILTER = []

def measure_frequencies() -> list[Frequency]:
    packets = packets_from_file(PACKET_SOURCE)
    pn_groups = group_packets_by_pn(packets)
    results: list[Frequency] = []
    for pn in pn_groups: # Only iterate on the returned portnums, the others are empty
        print(f"Determining byte frequencies for {pn.name} packets...")
        total_symbols = 0
        symbol_counts = {i: 0 for i in range(256)}
        payloads = [pack.payload for pack in pn_groups[pn]]
        for payload in payloads:
            for symbol in payload:
                if type(symbol) in (str, bytes):
                    symbol_counts[ord(symbol)] += 1
                elif type(symbol) == int:
                    symbol_counts[symbol] += 1
                else:
                    print(f"Unexpected symbol type: {type(symbol)} / {symbol!r}")
                total_symbols += 1
        symbol_freqs = {}
        for symbol,count in symbol_counts.items():
            new_freq = Frequency(pn, symbol, count, count/total_symbols)
            results.append(new_freq)
    return results
            

def packets_from_file(path: Path) -> list[Packet]:
    print(f"Reading packet data from {path}")
    source_lines = path.read_text().splitlines()
    parsed = [Packet.from_hex(d) for d in source_lines]
    print(f"Read {len(parsed):,} packets from file.")
    return parsed

def group_packets_by_pn(packets: list[Packet], keep_empties: bool = False) -> dict[PortNum, list[Packet]]:
    print("Grouping packets by portnum...")
    t0 = pc()
    packets_by_portnum: dict[PortNum, list] = {}
    
    for pn in PortNum:
        packets_by_portnum[pn] = []
    for packet in packets:
        packets_by_portnum[packet.portnum].append(packet)

    for pn in PortNum:
        these_packs = packets_by_portnum[pn]
        
        if len(these_packs) > 0:
            avg = mean([len(p.payload) for p in these_packs])
            print(f" - {pn.name:25} : {len(these_packs):5,} - avg len {avg:,.1f}")
        
        # Remove portnums with no packets - simplifies stats later
        if not keep_empties and len(these_packs) == 0:
            
            packets_by_portnum.pop(pn)
    print(f"Packet grouping complete. ({pc()-t0:.1f}s)")
    return packets_by_portnum


def measure_compressors() -> list[Measure]:
    packets = packets_from_file(PACKET_SOURCE)
    packets_by_portnum = group_packets_by_pn(packets)

    print()
    results = []
    print("Running compression tests...")
    for compressor, func in string_compressors.items():
        print(f"Testing using {compressor}...")
        t0 = pc()
        for pn, pn_packs in packets_by_portnum.items():
            if PORTNUM_FILTER:
                if pn.value not in PORTNUM_FILTER:
                    continue
            try:
                print(f" - Compressing {len(pn_packs):,} packets for {pn.name}...")
                t1 = pc()
                if len(pn_packs) > 10_000:
                    # I picked 32 DoP because that's how many logical cores my CPU has.
                    compressed = Parallel(n_jobs=32, verbose=1)(delayed(func)(packet.payload_str) for packet in pn_packs)
                else:
                    compressed = [func(packet.payload_str) for packet in pn_packs]
                elapsed = pc() - t1
                lengths = sorted(len(p) for p in compressed)  # Sorting so we can get mode
                results.append(Measure(pn, compressor, "Elapsed (s)", elapsed))
                for measurement_name, measure_func in stat_types.items():
                    results.append(Measure(pn, compressor, measurement_name, measure_func(lengths)))
            except Exception as ex:
                print(f"Error encountered while testing {pn} packets with {compressor}: {ex}")
        elapsed = pc() - t0
        print(f" - Total time for {compressor} was {elapsed:,.2f} seconds.")
        print()
    return results

if __name__ == "__main__":
    if RUN_MEASURE_COMPRESSIONS:
        measurements = measure_compressors()
        print(f"Ran {len(measurements):,} measurements.")
        COMPRESSION_STATS_PATH.write_bytes(orjson.dumps(measurements))
        print(f"Wrote {COMPRESSION_STATS_PATH.stat().st_size/1024:,.1f}kb of measurements as JSON.")
    else:
        measurements = orjson.loads(COMPRESSION_STATS_PATH.read_bytes())
        measurements = [Measure(**m) for m in measurements]
        print(f"Read {COMPRESSION_STATS_PATH.stat().st_size/1024:,.1f}kb of JSON, found {len(measurements):,} measurements..")
    
    if RUN_FREQ_ANALYSIS:
        frequencies: list[Frequency] = measure_frequencies()
        freq_by_port = {}
        for pn in PortNum:
            these_freqs = [f for f in frequencies if f.port_num == pn]
            these_freqs.sort(key=lambda f: f.frequency, reverse=True)
            freq_by_port[f"{pn.value}/{pn.name}"] = these_freqs
        PAYLOAD_FREQ_STATS_PATH.write_bytes(orjson.dumps(freq_by_port, option=orjson.OPT_INDENT_2))
  
    df = pd.DataFrame(measurements)
    print(df)
    print("Done.")




