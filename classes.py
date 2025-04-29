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

    @staticmethod
    def from_jarray(jarray: list[dict]) -> list["Frequency"]:
        out: list["Frequency"] = []
        for entry in jarray:
            out.append(Frequency(**entry))
        return out



stat_types = {
    "mean": statistics.mean,
    "median": statistics.median,
    "mode": statistics.mode,
    "min": min,
    "max": max
}
