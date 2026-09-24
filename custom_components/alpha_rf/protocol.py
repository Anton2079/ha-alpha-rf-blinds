"""RMS113 OOK encoder and receiver decoder.

The command framing was validated against the four Living Room motors. The
receiver accepts repeated Manchester copies and validates the protocol CRC.
"""

from __future__ import annotations

from dataclasses import dataclass

COMMAND_BITS = {"open": "1000", "close": "0010", "stop": "0100", "pair": "1010"}
BITS_COMMAND = {v: k for k, v in COMMAND_BITS.items()}
BIT_US = 400
PREAMBLE = "10" * 222 + "0" * 11
GAP = "0" * 17


def _bits(number: int, width: int) -> str:
    return format(number & ((1 << width) - 1), f"0{width}b")


def _xor(a: str, b: str) -> str:
    return "".join("1" if x != y else "0" for x, y in zip(a, b, strict=True))


def _crc(data: list[str]) -> str:
    crc = 0
    for i in range(7):
        byte = int(data[7 - i], 2)
        for bit in range(7, -1, -1):
            high = crc & 0x80
            crc = (crc << 1) & 0xFF
            if bool(high) != bool(byte & (1 << bit)):
                crc ^= 0x07
    return _bits(crc, 8)


def encode_bits(address: int, channel_map: int, action: str, counter: int) -> str:
    """Encode one complete, four-copy RMS113 RF frame."""
    if not 0 <= address <= 0xFFFF or not 0 < channel_map <= 0xFFFF:
        raise ValueError("Invalid RMS113 address or channel map")
    if action not in COMMAND_BITS or counter < 0:
        raise ValueError("Invalid RMS113 action or counter")
    channel = _bits(channel_map, 16)
    channel = channel[8:] + channel[:8]
    payload = "0" * 24 + _bits(address, 16) + COMMAND_BITS[action] + "0001" + channel
    data = [payload[i : i + 8] for i in range(0, 64, 8)]
    data[1] = _xor(_xor(_bits(counter, 8), data[2]), data[5])
    data[0] = _crc(data)
    for index in range(2, 8):
        data[index] = _xor(data[index], data[0])
    reversed_bytes = "".join(reversed(data))
    inverted = "".join("0" if bit == "1" else "1" for bit in reversed_bytes)
    encoded = "".join("10" if bit == "0" else "01" for bit in "0" + inverted)
    result = PREAMBLE + GAP.join([encoded] * 4)
    assert len(result) == 1026
    return result


def raw_timings(bits: str) -> list[int]:
    """Compress high/low bit runs into signed microsecond timings."""
    if not bits or bits[0] != "1":
        raise ValueError("RMS113 signal must start high")
    result: list[int] = []
    previous, length = bits[0], 0
    for bit in bits:
        if bit != previous:
            result.append(length * BIT_US * (1 if previous == "1" else -1))
            previous, length = bit, 0
        length += 1
    result.append(length * BIT_US * (1 if previous == "1" else -1))
    return result


@dataclass(frozen=True)
class Received:
    address: int
    channel_map: int
    action: str
    counter8: int


def _decode_copy(coded: str) -> Received | None:
    if len(coded) != 130:
        return None
    try:
        decoded = "".join({"10": "0", "01": "1"}[coded[i : i + 2]] for i in range(0, 130, 2))
    except KeyError:
        return None
    if decoded[0] != "0":
        return None
    encoded = "".join("0" if bit == "1" else "1" for bit in decoded[1:])
    data = list(reversed([encoded[i : i + 8] for i in range(0, 64, 8)]))
    crc = data[0]
    for index in range(2, 8):
        data[index] = _xor(data[index], crc)
    # Handheld RMS113 remotes use this byte too; Bond's zero value is not a
    # protocol constant. It participates in both the CRC and counter mask.
    if _crc(data) != crc or data[5][4:] != "0001":
        return None
    action = BITS_COMMAND.get(data[5][:4])
    if action is None:
        return None
    counter = int(_xor(_xor(data[1], data[2]), data[5]), 2)
    channel_map = (int(data[7], 2) << 8) | int(data[6], 2)
    if not channel_map:
        return None
    return Received(int(data[3] + data[4], 2), channel_map, action, counter)


def decode_bits(bits: str) -> Received | None:
    """Find a valid encoded copy even when the receiver clips the preamble."""
    for index in range(max(0, len(bits) - 130 + 1)):
        if bits[index : index + 2] not in ("10", "01"):
            continue
        result = _decode_copy(bits[index : index + 130])
        if result is not None:
            return result
    return None


def decode_timings(timings: list[int]) -> Received | None:
    """Decode raw OOK timings with tolerance for receiver clock variation."""
    if len(timings) < 100 or len(timings) > 3000:
        return None
    for bit_us in (400, 390, 410, 380, 420, 370, 430):
        for inverted in (False, True):
            parts = []
            for duration in timings:
                count = round(abs(duration) / bit_us)
                if count <= 0 or count > 600:
                    break
                parts.append(("1" if (duration > 0) != inverted else "0") * count)
            else:
                decoded = decode_bits("".join(parts))
                if decoded is not None:
                    return decoded
    return None
