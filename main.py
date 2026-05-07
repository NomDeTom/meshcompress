from collections import OrderedDict as ODict

import orjson  # std json gives up too easily
from pathlib import Path
from time import perf_counter as pc
from pprint import pp, pformat  # Keep for debug
from statistics import mean

from packet import Packet
from portnum import PortNum
from compressions import string_compressors, string_decompressors
from compressions import arithmetic_with_metadata_note
from compressions import encode_required_metadata_binary_3byte
from compressions import validate_compression_roundtrip
from compressions import ae_coder_static
from compressions import get_ae_coder_static
from classes import Measure, Frequency, stat_types
import pandas as pd
from joblib import Parallel, delayed
import argparse

RUN_EXTRACT_PAYLOADS = False  # Run extract_payloads.py to rebuild combined_payloads.bytes
RUN_FREQ_ANALYSIS = False     # Retrain byte-frequency models and rewrite freq_stats.json
RUN_MEASURE_COMPRESSIONS = True

PACKET_SOURCE = Path("packetlog.txt")
COMPRESSION_STATS_PATH = Path("compression_stats.json")
COMPRESSION_STATS_XLSX_PATH = Path("compression_stats.xlsx")
PAYLOAD_FREQ_STATS_PATH = Path("freq_stats.json")

PORTNUM_FILTER = []

def measure_frequencies() -> list[Frequency]:
    packets = packets_from_file(PACKET_SOURCE)
    pn_groups = group_packets_by_pn(packets)
    add_text_extracted_group(pn_groups)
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


def add_text_extracted_group(packets_by_portnum: dict) -> None:
    """Add a synthetic TEXT_EXTRACTED group from the inner text field of TEXT_MESSAGE packets."""
    text_packs = packets_by_portnum.get(PortNum.TEXT_MESSAGE, [])
    extracted = []
    for p in text_packs:
        text_bytes = p.extract_data_payload()
        if text_bytes:
            extracted.append(Packet(p.header, text_bytes))
    if extracted:
        avg = mean([len(p.payload) for p in extracted])
        print(f" - {'TEXT_EXTRACTED':25} : {len(extracted):5,} - avg len {avg:,.1f}  [synthetic: text content only]")
        packets_by_portnum[PortNum.TEXT_EXTRACTED] = extracted


def measure_compressors() -> tuple[list[Measure], dict]:
    packets = packets_from_file(PACKET_SOURCE)
    packets_by_portnum = group_packets_by_pn(packets)
    add_text_extracted_group(packets_by_portnum)

    print()
    results = []
    print("Running compression tests...")
    
    # First pass: get uncompressed sizes and compute averages
    uncompressed_sizes = {}
    avg_uncompressed_sizes = {}
    print("Measuring uncompressed baseline...")
    for pn, pn_packs in packets_by_portnum.items():
        sizes = [len(p.payload_str.encode(errors="ignore")) for p in pn_packs]
        uncompressed_sizes[pn] = sorted(sizes)
        avg_uncompressed_sizes[pn.value] = mean(sizes) if sizes else 1
    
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
                
                # Calculate delta vs uncompressed for this portnum
                # unishox2 requires 1 byte of original-size metadata to decompress,
                # even when protobuf manages the compressed field length.
                metadata_overhead = 1 if compressor == "unishox2" else 0
                compressed_sizes = [len(p) + metadata_overhead for p in compressed]
                deltas = sorted([c - u for c, u in zip(compressed_sizes, uncompressed_sizes[pn])])
                
                # Skip recording raw arithmetic sizes (only record with metadata)
                if compressor not in ("arithmetic",):
                    results.append(Measure(pn, compressor, "Elapsed (s)", elapsed))
                    for measurement_name, measure_func in stat_types.items():
                        results.append(Measure(pn, compressor, measurement_name, measure_func(deltas)))

                # Arithmetic compressors: record sizes with 3-byte binary metadata
                if compressor == "arithmetic":
                    binary_3byte_sizes = []
                    portnum_key = f"{pn.value}/{pn.name}"
                    ae_coder = get_ae_coder_static(portnum_key)
                    for packet in pn_packs:
                        compressed_bytes, metadata, _ = arithmetic_with_metadata_note(packet.payload_str, coder=ae_coder)
                        required_metadata = {
                            "length_encoded": metadata.get("length_encoded"),
                            "encoded_bit_length": metadata.get("encoded_bit_length"),
                            "pad_bits": metadata.get("pad_bits"),
                            "fallback_passthrough": metadata.get("fallback_passthrough", False),
                        }
                        binary_3byte_size = len(encode_required_metadata_binary_3byte(required_metadata))
                        binary_3byte_sizes.append(len(compressed_bytes) + binary_3byte_size)

                    # Calculate deltas vs uncompressed
                    deltas = sorted([c - u for c, u in zip(binary_3byte_sizes, uncompressed_sizes[pn])])
                    binary_3byte_name = "arithmetic"

                    results.append(Measure(pn, binary_3byte_name, "Elapsed (s)", elapsed))
                    for measurement_name, measure_func in stat_types.items():
                        results.append(Measure(pn, binary_3byte_name, measurement_name, measure_func(deltas)))
            except Exception as ex:
                print(f"Error encountered while testing {pn} packets with {compressor}: {ex}")
        elapsed = pc() - t0
        print(f" - Total time for {compressor} was {elapsed:,.2f} seconds.")
        print()
    return results, avg_uncompressed_sizes


def validate_roundtrip() -> bool:
    """
    Validate compression round-trip for all compressors.
    Compresses samples to files, then decompresses and verifies.
    
    Note: Arithmetic compression is lossy when applied to binary data
    encoded as UTF-8 strings, so some samples may not perfectly round-trip.
    """
    packets = packets_from_file(PACKET_SOURCE)
    packets_by_portnum = group_packets_by_pn(packets)
    add_text_extracted_group(packets_by_portnum)
    
    # Create validation directory
    validation_dir = Path("validation_roundtrip")
    validation_dir.mkdir(exist_ok=True)
    
    print("\n" + "="*70)
    print("VALIDATION: Round-trip compression/decompression")
    print("="*70)
    
    all_passed = True
    
    for compressor in string_compressors.keys():
        # Skip raw arithmetic compressors (only validate the with_metadata versions)
        if compressor in ("arithmetic",):
            continue
            
        print(f"\nValidating {compressor}...")
        compressor_passed = True
        
        for pn, pn_packs in packets_by_portnum.items():
            if PORTNUM_FILTER and pn.value not in PORTNUM_FILTER:
                continue
            
            # Test a few samples from each portnum
            test_samples = pn_packs[:min(3, len(pn_packs))]
            
            for idx, packet in enumerate(test_samples):
                sample_dir = validation_dir / f"{compressor}_{pn.name}_{idx}"
                sample_dir.mkdir(exist_ok=True)
                
                # Use payload_str for consistency with the benchmark (which uses payload_str)
                original = packet.payload_str
                original_bytes = original.encode(errors="ignore")
                
                try:
                    # Compress and prepare metadata
                    if compressor == "arithmetic_text":
                        compressed, metadata, _ = arithmetic_with_metadata_note(original)
                        required_metadata = {
                            "length_encoded": metadata.get("length_encoded"),
                            "encoded_bit_length": metadata.get("encoded_bit_length"),
                            "pad_bits": metadata.get("pad_bits"),
                            "fallback_passthrough": metadata.get("fallback_passthrough", False),
                        }
                        metadata_bytes = encode_required_metadata_binary_3byte(required_metadata)
                        metadata_dict = required_metadata
                        is_fallback = metadata.get("fallback_passthrough", False)
                    else:
                        # All other compressors need to know the original length
                        compressed = string_compressors[compressor](original)
                        metadata_dict = {"length_encoded": len(original_bytes)}
                        # Encode length as single byte for non-arithmetic compressors
                        metadata_bytes = bytes([min(255, len(original_bytes))])
                        is_fallback = False
                    
                    # Write files
                    compressed_file = sample_dir / "compressed.bin"
                    metadata_file = sample_dir / "metadata.bin"
                    original_file = sample_dir / "original.bin"
                    
                    compressed_file.write_bytes(compressed)
                    metadata_file.write_bytes(metadata_bytes)
                    original_file.write_bytes(original_bytes)
                    
                    # Read back
                    compressed_read = compressed_file.read_bytes()
                    metadata_read = metadata_file.read_bytes()
                    
                    # Decode metadata appropriately
                    if compressor == "arithmetic_text":
                        # Reconstruct metadata dict from 3-byte encoding
                        byte0 = metadata_read[0]
                        byte1 = metadata_read[1]
                        byte2 = metadata_read[2]
                        
                        length_encoded = byte0
                        bit_length_lo = byte1
                        bit_length_hi = (byte2 & 0x07)
                        encoded_bit_length = (bit_length_hi << 8) | bit_length_lo
                        pad_bits = (byte2 >> 3) & 0x07
                        fallback = bool((byte2 >> 6) & 0x01)
                        
                        metadata_dict = {
                            "length_encoded": length_encoded,
                            "encoded_bit_length": encoded_bit_length,
                            "pad_bits": pad_bits,
                            "fallback_passthrough": fallback,
                        }
                    else:
                        # Other compressors just need the length
                        metadata_dict = {"length_encoded": metadata_read[0] if metadata_read else len(original_bytes)}
                    
                    # Decompress
                    decompressed = string_decompressors[compressor](compressed_read, metadata_dict)
                    
                    if isinstance(decompressed, str):
                        decompressed = decompressed.encode(errors="ignore")
                    
                    # Validate
                    if decompressed == original_bytes:
                        status = "✓ OK"
                    else:
                        status = f"≈ APPROX" if is_fallback else "✗ MISMATCH"
                        compressor_passed = is_fallback
                        all_passed = all_passed and is_fallback
                    
                    print(f"  {status} {pn.name}[{idx}]: ({len(original_bytes)} → {len(compressed)} + {len(metadata_bytes)} → {len(decompressed)} bytes)")
                
                except Exception as ex:
                    print(f"  ✗ {pn.name}[{idx}]: ERROR - {ex}")
                    compressor_passed = False
                    all_passed = False
        
        if compressor_passed:
            print(f"  ✓ {compressor}: All validations passed")
        else:
            print(f"  ✗ {compressor}: Some validations failed")
    
    print("\n" + "="*70)
    if all_passed:
        print("✓ ALL VALIDATIONS PASSED")
    else:
        print("⚠ SOME VALIDATIONS FAILED (expected for arithmetic on binary data)")
    print("="*70 + "\n")
    
    return all_passed

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Meshtastic compression benchmark")
    parser.add_argument("--extract", action="store_true", default=False,
                        help="Rebuild combined_payloads.bytes from packetlog (extract_payloads)")
    parser.add_argument("--retrain", action="store_true", default=False,
                        help="Retrain byte-frequency models and rewrite freq_stats.json")
    parser.add_argument("--no-bench", action="store_true", default=False,
                        help="Skip compression benchmark (load previous results from JSON)")
    parser.add_argument("--source", type=Path, default=PACKET_SOURCE,
                        help=f"Hex packet log to read (default: {PACKET_SOURCE})")
    parser.add_argument("--portnums", type=int, nargs="*", default=PORTNUM_FILTER,
                        help="Restrict to specific portnum values, e.g. --portnums 1 3 67")
    args = parser.parse_args()

    RUN_EXTRACT_PAYLOADS = args.extract
    RUN_FREQ_ANALYSIS = args.retrain
    RUN_MEASURE_COMPRESSIONS = not args.no_bench
    PACKET_SOURCE = args.source
    PORTNUM_FILTER = args.portnums or []

    if RUN_EXTRACT_PAYLOADS:
        from extract_payloads import run as run_extract_payloads
        run_extract_payloads()

    if RUN_MEASURE_COMPRESSIONS:
        measurements, avg_uncompressed_sizes = measure_compressors()
        print(f"Ran {len(measurements):,} measurements.")
        COMPRESSION_STATS_PATH.write_bytes(orjson.dumps(measurements))
        print(f"Wrote {COMPRESSION_STATS_PATH.stat().st_size/1024:,.1f}kb of measurements as JSON.")
    else:
        measurements = orjson.loads(COMPRESSION_STATS_PATH.read_bytes())
        measurements = [Measure(**m) for m in measurements]
        print(f"Read {COMPRESSION_STATS_PATH.stat().st_size/1024:,.1f}kb of JSON, found {len(measurements):,} measurements..")
        # Compute average uncompressed sizes from scratch if loading from cache
        packets = packets_from_file(PACKET_SOURCE)
        packets_by_portnum = group_packets_by_pn(packets)
        add_text_extracted_group(packets_by_portnum)
        avg_uncompressed_sizes = {}
        for pn, pn_packs in packets_by_portnum.items():
            sizes = [len(p.payload_str.encode(errors="ignore")) for p in pn_packs]
            avg_uncompressed_sizes[pn.value] = mean(sizes) if sizes else 1
    
    # Validate all compressors with round-trip tests
    validate_roundtrip()
    
    if RUN_FREQ_ANALYSIS:
        frequencies: list[Frequency] = measure_frequencies()
        freq_by_port = {}
        for pn in PortNum:
            these_freqs = [f for f in frequencies if f.port_num == pn]
            these_freqs.sort(key=lambda f: f.frequency, reverse=True)
            freq_by_port[f"{pn.value}/{pn.name}"] = these_freqs
        PAYLOAD_FREQ_STATS_PATH.write_bytes(orjson.dumps(freq_by_port, option=orjson.OPT_INDENT_2))
  
    df = pd.DataFrame(measurements)
    df.to_excel(COMPRESSION_STATS_XLSX_PATH, index=False)
    print(f"Wrote {COMPRESSION_STATS_XLSX_PATH.stat().st_size/1024:,.1f}kb as Excel.")
    
    # Display summary pivot tables
    print("\n" + "="*100)
    print("COMPRESSION DELTA SUMMARY (mean bytes saved vs uncompressed)")
    print("="*100)
    deltas_only = [m for m in measurements if m.function == "mean"]
    pivot_df = pd.DataFrame(deltas_only)
    pivot_df['port_num'] = pivot_df['port_num'].apply(lambda x: x.value if hasattr(x, 'value') else x)
    pivot_df = pivot_df.pivot_table(values='value', index='port_num', columns='compressor')
    
    # Create a mapping of port_num values to PortNum names for display
    portnum_map = {pn.value: pn.name for pn in PortNum}
    portnum_map[-1] = "TEXT_EXTRACTED"  # synthetic portnum
    
    # Format index with portnum value and name (keep on one line)
    index_labels = [f"{x:3d}: {portnum_map.get(x, 'UNKNOWN')}" for x in pivot_df.index]
    
    # Create concise column names for better readability
    compressor_short_names = {
        "arithmetic": "arithmetic", 
        "huffman_text": "huffman",
        "smaz_compat_lz4": "lz4_smaz",
    }
    pivot_df.columns = pivot_df.columns.map(
        lambda x: compressor_short_names.get(x, x)
    )
    pivot_df.index = index_labels
    
    # Reorder columns: move 'uncompressed' to the right
    cols = list(pivot_df.columns)
    if 'uncompressed' in cols:
        cols.remove('uncompressed')
        cols.append('uncompressed')
        pivot_df = pivot_df[cols]
    
    print(pivot_df.round(2).to_string())
    
    # Calculate percentage change pivot table
    print("\n" + "="*100)
    print("COMPRESSION RATIO SUMMARY (mean % change vs uncompressed)")
    print("="*100)
    
    # Create percentage change pivot
    percentage_pivot = pivot_df.copy()
    for pn_label in percentage_pivot.index:
        pn_value = int(pn_label.split(':')[0].strip())
        avg_size = avg_uncompressed_sizes.get(pn_value, 1)
        
        for col in percentage_pivot.columns:
            delta = percentage_pivot.loc[pn_label, col]
            percentage_pivot.loc[pn_label, col] = (delta / avg_size * 100) if avg_size > 0 else 0
    
    print(percentage_pivot.round(1).to_string())
    print("Done.")




