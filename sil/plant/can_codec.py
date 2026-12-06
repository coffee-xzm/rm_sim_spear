"""C620 / M3508 CAN frames.

The frame semantics are the ones the firmware decodes, not a generic
"motor command" abstraction: C620 current control is four signed 16-bit
values packed big-endian into 0x200, and each ESC replies on 0x201..0x204
with angle / rpm / actual current / temperature.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

C620_CONTROL_ID = 0x200
C620_FEEDBACK_BASE = 0x201
C620_COMMAND_MAX = 16384
C620_CURRENT_MAX_A = 20.0

_CURRENT_FRAME = struct.Struct(">hhhh")
_FEEDBACK_FRAME = struct.Struct(">HhhBB")


def clamp_command(value: int) -> int:
    """Clamp a raw C620 current command to the range the ESC accepts."""
    return max(-C620_COMMAND_MAX, min(C620_COMMAND_MAX - 1, int(value)))


def command_to_current(command: int) -> float:
    """Convert a raw C620 command to amperes (20 A at the frame limit)."""
    return clamp_command(command) / float(C620_COMMAND_MAX) * C620_CURRENT_MAX_A


def current_to_command(current_a: float) -> int:
    """Convert amperes to the raw C620 feedback/command scale."""
    raw = int(round(current_a / C620_CURRENT_MAX_A * C620_COMMAND_MAX))
    return clamp_command(raw)


def encode_c620_currents(currents: tuple[int, int, int, int]) -> bytes:
    """Pack four raw current commands into the 0x200 control frame."""
    if len(currents) != 4:
        raise ValueError(f"expected 4 motor commands, got {len(currents)}")
    return _CURRENT_FRAME.pack(*(clamp_command(c) for c in currents))


def decode_c620_currents(data: bytes) -> tuple[int, int, int, int]:
    """Unpack the 0x200 control frame into four raw current commands."""
    if len(data) != 8:
        raise ValueError(f"expected 8 data bytes, got {len(data)}")
    return _CURRENT_FRAME.unpack(data)


@dataclass(frozen=True)
class C620Feedback:
    """One ESC's feedback, in the units the ESC actually reports."""

    angle: int
    rpm: int
    current: int
    temperature: int


def encode_c620_feedback(
    angle: int,
    rpm: int,
    current: int,
    temperature: int,
) -> bytes:
    """Pack one C620 feedback frame (0x201..0x204)."""
    return _FEEDBACK_FRAME.pack(
        int(angle) & 0xFFFF,
        max(-32768, min(32767, int(rpm))),
        max(-32768, min(32767, int(current))),
        max(0, min(255, int(temperature))),
        0,
    )


def decode_c620_feedback(data: bytes) -> C620Feedback:
    """Unpack one C620 feedback frame."""
    if len(data) != 8:
        raise ValueError(f"expected 8 data bytes, got {len(data)}")
    angle, rpm, current, temperature, _reserved = _FEEDBACK_FRAME.unpack(data)
    return C620Feedback(angle=angle, rpm=rpm, current=current, temperature=temperature)
