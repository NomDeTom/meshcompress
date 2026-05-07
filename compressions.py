import gzip
import orjson
from pathlib import Path

try:
    import smaz
except Exception:
    smaz = None
try:
    import lz4.block
except Exception:
    lz4 = None
import unishox2
from dahuffman import HuffmanCodec

from arithmetic_compressor import AECompressor
from arithmetic_compressor.models import StaticModel, BaseFrequencyTable, PPMModel

from classes import Frequency

# TODO: RLE, Huffman
# TODO: gzip, LZ4, shoco, MiniLZO/LibLZF, Heatshrink

def uncompress_wrap(to_compress: str|bytes):
    # Always return bytes to match other compressors
    if isinstance(to_compress, str):
        return to_compress.encode(errors="ignore")
    return to_compress

def gzip_wrap(to_compress: str|bytes):
    if isinstance(to_compress, str):
        return gzip.compress(to_compress.encode())

def smaz_wrap(to_compress: str|bytes):
    replace_tuple = (b"\x00", "") if isinstance(to_compress, bytes) else ("\x00", "")
    null_filtered = to_compress.replace(*replace_tuple)
    return smaz.compress(null_filtered)

def lz4_wrap(to_compress: str|bytes):
    if isinstance(to_compress, str):
        to_compress = to_compress.encode(errors="ignore")
    # Use raw LZ4 block to keep wrapper overhead low for short payloads.
    return lz4.block.compress(to_compress, store_size=False)

def unishox_wrap(to_compress: str|bytes):
    small, og_size = unishox2.compress(to_compress)
    return int.to_bytes(og_size, 1, "big") + small

# Load all portnum frequency tables
_all_freq_stats = orjson.loads(Path("freq_stats.json").read_bytes())

# Default frequency table for portnums with no data
_default_freq_key = "1/TEXT_MESSAGE"
_default_freqs = _all_freq_stats.get(_default_freq_key, [])
if not _default_freqs:
    raise ValueError(f"Default frequency table {_default_freq_key} not found or empty")

# Create a dictionary of coders per portnum
_ae_coders_static: dict[str, AECompressor] = {}

for portnum_key, freq_list in _all_freq_stats.items():
    # Skip empty frequency tables - they'll use the default
    if not freq_list:
        continue
    freq_objs = Frequency.from_jarray(freq_list)
    freq_dict = {entry.char: entry.frequency for entry in freq_objs}
    _ae_coders_static[portnum_key] = AECompressor(StaticModel(freq_dict))

# Default to TEXT_MESSAGE for backward compatibility
freqs: list[dict] = _all_freq_stats.get("1/TEXT_MESSAGE")
freqs: list[Frequency] = Frequency.from_jarray(freqs)
freqs: dict[str, float] = {entry.char:entry.frequency for entry in freqs}
# Use StaticModel for stateless compression (no adaptation during compression)
ae_coder_static = _ae_coders_static.get("1/TEXT_MESSAGE", AECompressor(StaticModel(freqs)))

def get_ae_coder_static(portnum_key: str) -> AECompressor:
    """Get stateless arithmetic coder for a specific portnum. Falls back to TEXT_MESSAGE if not available."""
    if portnum_key in _ae_coders_static:
        return _ae_coders_static[portnum_key]
    # Fall back to default (TEXT_MESSAGE)
    return ae_coder_static

def arithmetic_wrap(to_compress: str|bytes):
    """Wrapper for stateless arithmetic compression (used internally)."""
    return arithmetic_with_metadata_note(to_compress, coder=ae_coder_static)[0]

def arithmetic_with_metadata_note(to_compress: str|bytes, coder=None) -> tuple[bytes, dict, int]:
    """
    Return arithmetic-compressed bytes with the metadata required for decode.
    
    Args:
      to_compress: Data to compress
      coder: AECompressor instance (defaults to static model)

    Returns:
      compressed_bytes: packed arithmetic bitstream bytes
      metadata: decode metadata payload
      metadata_size_bytes: serialized metadata size in bytes
    """
    if coder is None:
        coder = ae_coder_static
        
    encoded = to_compress
    if isinstance(to_compress, str):
        encoded = to_compress.encode(errors="ignore")

    try:
        bits = coder.compress(to_compress)
    except Exception:
        metadata = {
            "codec": "arithmetic_compressor",
            "model": "SimpleAdaptiveModel",
            "freq_table": "freq_stats.json:1/TEXT_MESSAGE",
            "length_encoded": len(encoded),
            "encoded_bit_length": len(encoded) * 8,
            "pad_bits": 0,
            "fallback_passthrough": True,
        }
        metadata_size_bytes = len(orjson.dumps(metadata))
        return encoded, metadata, metadata_size_bytes

    bitstring = ''.join(str(bit) for bit in bits)
    encoded_bit_length = len(bitstring)
    pad_bits = (8 - encoded_bit_length % 8) % 8
    bitstring = ("0" * pad_bits) + bitstring

    as_bytes = []
    for i in range(len(bitstring)//8):
        byte_bits = bitstring[i*8 : (i+1)*8]
        byte = bytes([int(byte_bits, 2)])
        as_bytes.append(byte)
    compressed_bytes = b"".join(as_bytes)

    metadata = {
        "codec": "arithmetic_compressor",
        "model": "SimpleAdaptiveModel",
        "freq_table": "freq_stats.json:1/TEXT_MESSAGE",
        "length_encoded": len(encoded),
        "encoded_bit_length": encoded_bit_length,
        "pad_bits": pad_bits,
    }
    metadata_size_bytes = len(orjson.dumps(metadata))
    return compressed_bytes, metadata, metadata_size_bytes

def encode_required_metadata_binary_3byte(required_metadata: dict) -> bytes:
    """
    Encode required arithmetic metadata as a 3-byte binary packet.
    
    Layout (23 bits total):
      Byte 0:   length_encoded (uint8, 8 bits)
      Byte 1:   encoded_bit_length[0:8] (8 bits)
      Byte 2:   encoded_bit_length[8:11] (3 bits, bits 0-2)
                pad_bits[0:3] (3 bits, bits 3-5)
                fallback_passthrough (1 bit, bit 6)
                reserved (1 bit, bit 7)
    
    Note: encoded_bit_length is limited to 11 bits (0-2047), which covers
    the theoretical maximum of ~2040 bits for a 255-byte payload.
    """
    length_encoded = int(required_metadata.get("length_encoded", 0) or 0)
    encoded_bit_length = int(required_metadata.get("encoded_bit_length", 0) or 0)
    pad_bits = int(required_metadata.get("pad_bits", 0) or 0)
    fallback_passthrough = 1 if required_metadata.get("fallback_passthrough", False) else 0
    
    # Clamp/validate ranges
    length_encoded = min(255, length_encoded)
    encoded_bit_length = min(2047, encoded_bit_length)  # 11-bit max
    pad_bits = pad_bits & 0x07  # 3 bits
    
    # Build the 3-byte packet
    byte0 = length_encoded
    byte1 = encoded_bit_length & 0xFF  # Lower 8 bits
    byte2 = (
        ((encoded_bit_length >> 8) & 0x07) |  # Upper 3 bits of bit_length (bits 0-2)
        ((pad_bits & 0x07) << 3) |             # pad_bits (bits 3-5)
        ((fallback_passthrough & 0x01) << 6)   # fallback flag (bit 6)
        # bit 7 is reserved
    )
    
    return bytes([byte0, byte1, byte2])

all_payloads = Path("combined_payloads.bytes").read_bytes()
huff_codec = HuffmanCodec.from_data(all_payloads)
def huffman_wrap(to_compress: str|bytes):
    if isinstance(to_compress, str):
        to_compress = to_compress.encode(errors="ignore")
    compressed = huff_codec.encode(to_compress)
    return compressed


# ===== Decompression wrappers =====

def uncompress_unwrap(compressed: bytes, metadata: dict = None):
    """Decompress 'uncompressed' (identity function)."""
    # Ensure we return bytes
    if isinstance(compressed, str):
        return compressed.encode(errors="ignore")
    return compressed

def gzip_unwrap(compressed: bytes, metadata: dict = None):
    """Decompress gzip data."""
    return gzip.decompress(compressed)

def lz4_unwrap(compressed: bytes, metadata: dict = None):
    """Decompress LZ4 data. Metadata contains original size."""
    if not metadata or "length_encoded" not in metadata:
        raise ValueError("LZ4 decompression requires length_encoded in metadata")
    original_size = metadata["length_encoded"]
    return lz4.block.decompress(compressed, uncompressed_size=original_size)

def unishox_unwrap(compressed: bytes, metadata: dict = None):
    """Decompress unishox2 data. Metadata contains original size."""
    if not metadata or "length_encoded" not in metadata:
        raise ValueError("Unishox decompression requires length_encoded in metadata")
    original_size = metadata["length_encoded"]
    decompressed = unishox2.decompress(compressed[1:], original_size)
    return decompressed

def arithmetic_unwrap(compressed: bytes, metadata: dict = None, coder=None):
    """Decompress arithmetic-encoded data using 3-byte metadata."""
    if coder is None:
        coder = ae_coder_static
        
    if not metadata:
        raise ValueError("Arithmetic decompression requires metadata")
    
    fallback = metadata.get("fallback_passthrough", False)
    if fallback:
        # Fallback to passthrough
        return compressed
    
    length_encoded = metadata["length_encoded"]
    encoded_bit_length = metadata["encoded_bit_length"]
    pad_bits = metadata["pad_bits"]
    
    # Reconstruct bitstring from bytes
    bitstring = ""
    for byte in compressed:
        bitstring += format(byte, '08b')
    
    # Remove padding bits
    bitstring = bitstring[pad_bits:]
    
    # Decompress using arithmetic coder
    bits = [int(b) for b in bitstring[:encoded_bit_length]]
    decompressed = coder.decompress(bits, length_encoded=length_encoded)
    
    # ae_coder.decompress returns a list of characters
    if isinstance(decompressed, list):
        decompressed = ''.join(decompressed)
    
    if isinstance(decompressed, str):
        return decompressed.encode(errors="ignore")
    return decompressed

def huffman_unwrap(compressed: bytes, metadata: dict = None):
    """Decompress Huffman data."""
    return huff_codec.decode(compressed)


string_compressors = {
    "uncompressed": uncompress_wrap,
    "huffman_text": huffman_wrap,
    "unishox2": unishox_wrap,
    "gzip": gzip_wrap,
    "arithmetic": arithmetic_wrap,
}

if smaz is not None:
    string_compressors["smaz"] = smaz_wrap
elif lz4 is not None:
    string_compressors["smaz_compat_lz4"] = lz4_wrap


# Decompression mapping
string_decompressors = {
    "uncompressed": uncompress_unwrap,
    "huffman_text": huffman_unwrap,
    "unishox2": unishox_unwrap,
    "gzip": gzip_unwrap,
    "arithmetic": arithmetic_unwrap,
}

if smaz is not None:
    string_decompressors["smaz"] = smaz.decompress
elif lz4 is not None:
    string_decompressors["smaz_compat_lz4"] = lz4_unwrap


def validate_compression_roundtrip(original: str|bytes, compressor_name: str, 
                                    compressed: bytes = None, metadata: dict = None) -> bool:
    """
    Validate that compression -> decompression round-trip preserves data.
    
    If compressed/metadata are None, will compress original first.
    Returns True if decompressed matches original.
    """
    # Ensure original is bytes for comparison
    if isinstance(original, str):
        original_bytes = original.encode(errors="ignore")
    else:
        original_bytes = original
    
    # Compress if not provided
    if compressed is None:
        if compressor_name == "arithmetic":
            compressed, metadata, _ = arithmetic_with_metadata_note(original, coder=ae_coder_static)
        else:
            compressed = string_compressors[compressor_name](original)
            metadata = None
    
    # Get decompressor
    decompressor = string_decompressors.get(compressor_name)
    if not decompressor:
        raise ValueError(f"No decompressor for {compressor_name}")
    
    # Decompress
    decompressed = decompressor(compressed, metadata)
    
    # Ensure decompressed is bytes for comparison
    if isinstance(decompressed, str):
        decompressed = decompressed.encode(errors="ignore")
    
    return decompressed == original_bytes


def test_arith():
    """Aritmetic encoding was tricky to get working. I'm keeping this test around as a reference."""
    test_string = "Now is the time for all good dogs to bark."
    freqs: list[dict] = orjson.loads(Path("freq_stats.json").read_bytes()).get("1/TEXT_MESSAGE")
    freqs: list[Frequency] = Frequency.from_jarray(freqs)
    freqs: dict[str, float] = {entry.char:entry.frequency for entry in freqs}
    model = StaticModel(freqs)
    coder = AECompressor(model)
    
    small = arithmetic_wrap(test_string)
    small_bits = coder.compress(test_string)
    print(f"small= {small.hex(sep=' ')} / {small}")

    big = coder.decompress(small_bits, length_encoded=len(test_string))
    print(f"{big=}")
    
    compression = (1 - len(small)/ len(test_string)) * 100
    print(f"test string started at {len(test_string)} bytes and compressed to {len(small)} bytes, {compression:.2f}% smaller.")
    pass

if __name__ == "__main__":
    # This is just here for testing new compressors    
    all_payloads = Path("combined_payloads.bytes").read_bytes()
    test_string = b"Now is the time for all good dogs to bark."
    
    codec = HuffmanCodec.from_data(all_payloads)
    small = codec.encode(test_string)
    print(f"small= {small.hex(sep=' ')} / {small}")

    big = codec.decode(small)
    print(f"{big=}")
    
    compression = (1 - len(small)/ len(test_string)) * 100
    print(f"test string started at {len(test_string)} bytes and compressed to {len(small)} bytes, {compression:.2f}% smaller.")
    pass
