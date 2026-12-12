"""IR frame encoders and decoders.

Pulse values are durations in microseconds: positive values represent a mark
and negative values represent a space. This is the convention used by many
raw IR tools, but is kept independent of any hardware library here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class DecodedFrame:
    protocol: str
    frequency_hz: int
    address: int
    command: int

    def fingerprint(self) -> str:
        return (
            f"{self.protocol.lower()}:{self.frequency_hz}:"
            f"{self.address:x}:{self.command:x}"
        )


def _bit_string_le(value: int, bits: int) -> list[int]:
    return [(value >> offset) & 1 for offset in range(bits)]


def encode_nec(address: int, command: int) -> list[int]:
    """Encode an NEC frame, including the normal 9 ms leader and 560 us bit cell."""
    if not 0 <= address <= 0xFF or not 0 <= command <= 0xFF:
        raise ValueError("NEC address and command must be 8-bit values")
    frame = [9000, -4500]
    for bit in [*_bit_string_le(address, 8), *_bit_string_le(address ^ 0xFF, 8),
                *_bit_string_le(command, 8), *_bit_string_le(command ^ 0xFF, 8)]:
        frame.extend((560, -1690 if bit else -560))
    return [*frame, 560]


def decode_nec(pulses: Iterable[int], frequency_hz: int = 38000) -> DecodedFrame:
    values = list(pulses)
    if len(values) != 67 or values[:2] != [9000, -4500]:
        raise ValueError("not an NEC frame")
    bits: list[int] = []
    for mark, space in zip(values[2:-1:2], values[3:-1:2]):
        if mark != 560 or abs(space) not in (560, 1690):
            raise ValueError("invalid NEC pulse")
        bits.append(int(abs(space) == 1690))

    def byte(start: int) -> int:
        return sum(bit << offset for offset, bit in enumerate(bits[start:start + 8]))

    address, address_inverse, command, command_inverse = (
        byte(0), byte(8), byte(16), byte(24)
    )
    if address_inverse != (address ^ 0xFF) or command_inverse != (command ^ 0xFF):
        raise ValueError("invalid NEC complement bytes")
    return DecodedFrame("NEC", frequency_hz, address, command)


def encode_sony12(address: int, command: int) -> list[int]:
    """Encode a 12-bit Sony SIRC frame (7 command bits, 5 address bits)."""
    if not 0 <= command <= 0x7F or not 0 <= address <= 0x1F:
        raise ValueError("Sony SIRC command must be 7-bit and address 5-bit")
    pulses = [2400, -600]
    for bit in [*_bit_string_le(command, 7), *_bit_string_le(address, 5)]:
        pulses.extend((1200 if bit else 600, -600))
    return pulses


def decode_sony12(pulses: Iterable[int], frequency_hz: int = 40000) -> DecodedFrame:
    values = list(pulses)
    if len(values) != 26 or values[:2] != [2400, -600]:
        raise ValueError("not a Sony 12-bit frame")
    bits = []
    for mark, space in zip(values[2::2], values[3::2]):
        if mark not in (600, 1200) or space != -600:
            raise ValueError("invalid Sony SIRC pulse")
        bits.append(int(mark == 1200))
    command = sum(bit << offset for offset, bit in enumerate(bits[:7]))
    address = sum(bit << offset for offset, bit in enumerate(bits[7:]))
    return DecodedFrame("Sony12", frequency_hz, address, command)


def encode(frame: DecodedFrame) -> list[int]:
    protocol = frame.protocol.lower()
    if protocol == "nec":
        return encode_nec(frame.address, frame.command)
    if protocol in {"sony", "sony12", "sirc12"}:
        return encode_sony12(frame.address, frame.command)
    raise ValueError(f"unsupported protocol: {frame.protocol}")


def decode(pulses: Iterable[int], frequency_hz: int) -> DecodedFrame:
    values = list(pulses)
    errors = []
    for decoder in (decode_nec, decode_sony12):
        try:
            return decoder(values, frequency_hz)
        except ValueError as exc:
            errors.append(str(exc))
    raise ValueError(f"unknown IR frame ({'; '.join(errors)})")


def validate_pulses(pulses: Iterable[int]) -> list[int]:
    values = list(pulses)
    if not values:
        raise ValueError("pulse train cannot be empty")
    if len(values) > 4096:
        raise ValueError("pulse train cannot exceed 4096 entries")
    if any(type(value) is not int or value == 0 or abs(value) > 1_000_000
           for value in values):
        raise ValueError("pulse values must be non-zero integer microseconds up to 1 second")
    if values[0] < 0 or any(
        (value > 0) != (index % 2 == 0) for index, value in enumerate(values)
    ):
        raise ValueError("pulse train must alternate mark, space starting with a mark")
    return values

