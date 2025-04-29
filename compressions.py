import gzip
import orjson
from pathlib import Path

import smaz
import unishox2
from dahuffman import HuffmanCodec

from arithmetic_compressor import AECompressor
from arithmetic_compressor.models import StaticModel,BaseFrequencyTable, PPMModel, SimpleAdaptiveModel

from classes import Frequency

# TODO: RLE, Huffman
# TODO: gzip, LZ4, shoco, MiniLZO/LibLZF, Heatshrink

def uncompress_wrap(to_compress: str|bytes):
    return to_compress

def gzip_wrap(to_compress: str|bytes):
    if isinstance(to_compress, str):
        return gzip.compress(to_compress.encode())

def smaz_wrap(to_compress: str|bytes):
    replace_tuple = (b"\x00", "") if isinstance(to_compress, bytes) else ("\x00", "")
    null_filtered = to_compress.replace(*replace_tuple)
    return smaz.compress(null_filtered)

def unishox_wrap(to_compress: str|bytes):
    small, og_size = unishox2.compress(to_compress)
    return int.to_bytes(og_size, 1, "big") + small

freqs: list[dict] = orjson.loads(Path("freq_stats.json").read_bytes()).get("1/TEXT_MESSAGE")
freqs: list[Frequency] = Frequency.from_jarray(freqs)
freqs: dict[str, float] = {entry.char:entry.frequency for entry in freqs}
ae_coder = AECompressor(SimpleAdaptiveModel(freqs))
def arithmetic_wrap(to_compress: str|bytes):
    try:
        bits = ae_coder.compress(to_compress)
    except Exception as ex:
        if isinstance(to_compress, str):
            as_bytes = to_compress.encode(errors="ignore")
        return to_compress
    bits = ''.join(str(bit) for bit in bits)
    need_pad = 8 - len(bits) % 8
    bits = "0" * need_pad + bits
    as_bytes = []
    for i in range(len(bits)//8):
        byte_bits = bits[i*8 : (i+1)*8]
        byte = bytes([int(byte_bits, 2)])
        as_bytes.append(byte)
    return b"".join(as_bytes)

all_payloads = Path("combined_payloads.bytes").read_bytes()
huff_codec = HuffmanCodec.from_data(all_payloads)
def huffman_wrap(to_compress: str|bytes):
    if isinstance(to_compress, str):
        to_compress = to_compress.encode(errors="ignore")
    compressed = huff_codec.encode(to_compress)
    return compressed
    

string_compressors = {
    "uncompressed": uncompress_wrap,
    "huffman_text": huffman_wrap,
    "smaz": smaz_wrap,
    "unishox2": unishox_wrap,
    "gzip": gzip_wrap,
    "arithmetic_text": arithmetic_wrap,
}


def test_arith():
    """Aritmetic encoding was tricky to get working. I'm keeping this test around as a reference."""
    test_string = "Now is the time for all good dogs to bark."
    freqs: list[dict] = orjson.loads(Path("freq_stats.json").read_bytes()).get("1/TEXT_MESSAGE")
    freqs: list[Frequency] = Frequency.from_jarray(freqs)
    freqs: dict[str, float] = {entry.char:entry.frequency for entry in freqs}
    model = SimpleAdaptiveModel(freqs)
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
