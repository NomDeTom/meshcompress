from dataclasses import dataclass
import statistics
from pathlib import Path
from typing import ClassVar
from portnum import PortNum
import binascii

@dataclass
class Measure:
    port_num: PortNum
    compressor: str
    function: str
    value: float

@dataclass
class Frequency:
    port_num: PortNum
    byte: int
    count: int
    frequency: float
    hex: str = None
    char: str = None
    
    delimiter: ClassVar[str] = ":"
    
    def __post_init__(self):
        # These should be properties, but then they aren't included in JSON dumps.
        self.hex = self.byte.to_bytes(1, "big").hex()
        self.char = chr(self.byte)

    def minimal_str(self):
        return f"{self.char}{self.delimiter}{self.frequency}"

    
def freq_list_to_file(freqs: list["Frequency"], filepath: str):
    lines = [f"{f.hex}{Frequency.delimiter}{f.frequency}" for f in freqs]
    out_path = Path(filepath)
    out_path.write_text("\n".join(lines))


def freq_list_from_file(filepath: str, invert: bool = False) -> dict[str, float]:
    path = Path(filepath)
    if not path.exists(): raise FileNotFoundError(f"Can't find file {path.absolute()}")
    lines = path.read_text().splitlines()
    results = {}
    for line in lines:
        symbol_hex, freq = line.split(Frequency.delimiter)
        symbol = binascii.unhexlify(symbol_hex).decode()
        freq = float(freq)
        if invert: results[symbol] = 1 if freq == 0 else 1/freq
        else: results[symbol] = freq
    return results



stat_types = {
    "mean": statistics.mean,
    "median": statistics.median,
    "mode": statistics.mode,
    "min": min,
    "max": max
}
