import gzip
import string
import orjson
import binascii
from pathlib import Path

import smaz
import unishox2
from dahuffman import HuffmanCodec

from arithmetic_compressor import AECompressor
from arithmetic_compressor.models import StaticModel,BaseFrequencyTable, PPMModel, SimpleAdaptiveModel

from results import Frequency, freq_list_from_file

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

freqs = freq_list_from_file("text_stats.txt")
ae_coder = AECompressor(SimpleAdaptiveModel(freqs))
def arithmetic_wrap(to_compress: str|bytes):
    try:
        bits = ae_coder.compress(to_compress)
    except Exception as ex:
        print(ex)
        pass
    bits = ''.join(str(bit) for bit in bits)
    need_pad = 8 - len(bits) % 8
    bits = "0" * need_pad + bits
    as_bytes = []
    for i in range(len(bits)//8):
        byte_bits = bits[i*8 : (i+1)*8]
        byte = bytes([int(byte_bits, 2)])
        as_bytes.append(byte)
    return b"".join(as_bytes)
    
def getbytes(bits):
    done = False
    while not done:
        byte = 0
        for _ in range(0, 8):
            try:
                bit = next(bits)
            except StopIteration:
                bit = 0
                done = True
            byte = (byte << 1) | bit
        yield byte
    

string_compressors = {
    "uncompressed": uncompress_wrap,
    "arithmetic_TEXT": arithmetic_wrap,
    "smaz": smaz_wrap,
    "unishox2": unishox_wrap,
    "gzip": gzip_wrap,
}

if __name__ == "__main__":
    # This code is just here for testing new compressors    
    
    test_string = "Now is the time for all good dogs to bark."
    freqs = freq_list_from_file("text_stats.txt")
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