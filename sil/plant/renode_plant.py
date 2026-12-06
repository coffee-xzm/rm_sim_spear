"""Lockstep M3508 plant driven by Renode's CAN hook.

Wire protocol (13-byte records, little-endian)::

    u32 id | u8 len | u8[8] data

CAN frames use their 11-bit standard id.  Control records use ids above
0xFFFF0000:

    0xFFFF0010 RUN       data = u32 dt_us; run Renode for exactly dt_us
    0xFFFF00AC ACK       one per injected frame (ignored by this program)
    0xFFFF00AD STEP_DONE data = u64 virtual time in us

The plant sends four feedback frames first, then RUN.  Renode injects the
feedback, runs one millisecond of virtual time, and returns every frame the
firmware sent during that millisecond.  The firmware therefore sees feedback
at the beginning of the step, and its command takes effect on the next step:
one step of bus latency, matching the real 1 kHz CAN loop.
"""

from __future__ import annotations

import argparse
import csv
import json
import socket
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .can_codec import (
    C620_CONTROL_ID,
    C620_FEEDBACK_BASE,
    decode_c620_currents,
    encode_c620_feedback,
)
from .m3508 import M3508

_RECORD = struct.Struct("<IB8s")
_ID_RUN = 0xFFFF0010
_ID_ACK = 0xFFFF00AC
_ID_STEP_DONE = 0xFFFF00AD


@dataclass(frozen=True)
class CanFrame:
    can_id: int
    data: bytes


def pack_can(can_id: int, data: bytes) -> bytes:
    if not 0 <= can_id <= 0x7FF:
        raise ValueError(f"standard CAN id out of range: {can_id:#x}")
    if len(data) > 8:
        raise ValueError(f"CAN payload too long: {len(data)}")
    return _RECORD.pack(can_id, len(data), data.ljust(8, b"\x00"))


def pack_run(dt_us: int) -> bytes:
    if dt_us <= 0:
        raise ValueError("dt_us must be positive")
    return _RECORD.pack(_ID_RUN, 4, struct.pack("<I", dt_us).ljust(8, b"\x00"))


def pack_step_done(sim_us: int) -> bytes:
    return _RECORD.pack(_ID_STEP_DONE, 8, struct.pack("<Q", sim_us))


def unpack_record(raw: bytes) -> tuple[int, bytes]:
    if len(raw) != _RECORD.size:
        raise ValueError(f"expected {_RECORD.size} bytes, got {len(raw)}")
    can_id, length, data = _RECORD.unpack(raw)
    if length > 8:
        raise ValueError(f"record length {length} exceeds 8")
    return can_id, data[:length]


class RenodeLink:
    """Blocking TCP client for the Renode monitor-level CAN hook."""

    def __init__(self, host: str, port: int, connect_timeout_s: float) -> None:
        self.host = host
        self.port = port
        deadline = time.monotonic() + connect_timeout_s
        last_error: OSError | None = None
        while True:
            try:
                self._sock = socket.create_connection((host, port), timeout=1.0)
                break
            except OSError as exc:
                last_error = exc
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"could not connect to Renode hook at {host}:{port}: {last_error}"
                    ) from exc
                time.sleep(0.1)
        self._sock.settimeout(None)

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def _send(self, record: bytes) -> None:
        self._sock.sendall(record)

    def _recv(self) -> tuple[int, bytes]:
        buf = bytearray()
        while len(buf) < _RECORD.size:
            chunk = self._sock.recv(_RECORD.size - len(buf))
            if not chunk:
                raise ConnectionError("Renode hook closed the connection")
            buf.extend(chunk)
        return unpack_record(bytes(buf))

    def _read_until_done(self) -> tuple[list[CanFrame], int]:
        frames: list[CanFrame] = []
        while True:
            can_id, data = self._recv()
            if can_id == _ID_STEP_DONE:
                sim_us = struct.unpack("<Q", data[:8])[0]
                return frames, sim_us
            if can_id == _ID_ACK:
                continue
            if can_id < 0xFFFF0000:
                frames.append(CanFrame(can_id=can_id, data=data))
                continue
            raise ValueError(f"unexpected control record {can_id:#x}")

    def step(
        self,
        dt_us: int,
        feedback: Iterable[tuple[int, bytes]],
    ) -> tuple[list[CanFrame], int]:
        # The C620 delivers four frames per millisecond.  Injecting all four
        # before one RunFor(1 ms) overflows the emulated bxCAN FIFO (depth 3),
        # so spread them over four equal sub-steps.  The firmware still sees a
        # 1 kHz loop; only the feedback phase is staggered.
        feedback = list(feedback)
        if not feedback:
            self._send(pack_run(dt_us))
            return self._read_until_done()

        base = dt_us // len(feedback)
        frames: list[CanFrame] = []
        sim_us = 0
        for index, (can_id, data) in enumerate(feedback):
            sub_dt = base if index < len(feedback) - 1 else dt_us - base * (len(feedback) - 1)
            self._send(pack_can(can_id, data))
            self._send(pack_run(sub_dt))
            received, sim_us = self._read_until_done()
            frames.extend(received)
        return frames, sim_us


def _offline_command(step: int) -> int:
    """Triangle wave used only by --offline, so the model can be exercised."""
    period = 2000
    phase = step % period
    if phase < period // 2:
        return -12000 + phase * 24
    return 12000 - (phase - period // 2) * 24


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3600)
    parser.add_argument("--duration-ms", type=int, default=5000)
    parser.add_argument("--dt-us", type=int, default=1000)
    parser.add_argument("--connect-timeout", type=float, default=20.0)
    parser.add_argument("--log", type=Path, default=None)
    parser.add_argument(
        "--offline",
        action="store_true",
        help="run the motor model without Renode (no CAN, no lockstep)",
    )
    args = parser.parse_args(argv)

    if args.dt_us <= 0:
        parser.error("--dt-us must be positive")
    steps = max(1, args.duration_ms * 1000 // args.dt_us)
    motors = [M3508() for _ in range(4)]
    commands = [0, 0, 0, 0]

    link = None
    if not args.offline:
        link = RenodeLink(args.host, args.port, args.connect_timeout)

    log_file = None
    writer = None
    if args.log is not None:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        log_file = args.log.open("w", newline="")
        writer = csv.writer(log_file)
        writer.writerow(
            [
                "sim_us",
                "step",
                "cmd0",
                "cmd1",
                "cmd2",
                "cmd3",
                "rpm0",
                "rpm1",
                "rpm2",
                "rpm3",
                "current0",
                "current1",
                "current2",
                "current3",
                "angle0",
                "angle1",
                "angle2",
                "angle3",
                "rx_frames",
            ]
        )

    rx_frames = 0
    sim_us = 0
    try:
        for step in range(steps):
            if args.offline:
                commands = [_offline_command(step)] * 4
            for motor, command in zip(motors, commands):
                motor.set_command(command)
                motor.step(args.dt_us / 1_000_000.0)

            feedback = [
                (C620_FEEDBACK_BASE + index, encode_c620_feedback(
                    motor.feedback().angle,
                    motor.feedback().rpm,
                    motor.feedback().current,
                    motor.feedback().temperature,
                ))
                for index, motor in enumerate(motors)
            ]

            if link is None:
                sim_us += args.dt_us
                received: list[CanFrame] = []
            else:
                received, sim_us = link.step(args.dt_us, feedback)
                rx_frames += len(received)
                for frame in received:
                    if frame.can_id == C620_CONTROL_ID and len(frame.data) == 8:
                        commands = list(decode_c620_currents(frame.data))

            if writer is not None:
                writer.writerow(
                    [
                        sim_us,
                        step,
                        *commands,
                        *(motor.feedback().rpm for motor in motors),
                        *(motor.feedback().current for motor in motors),
                        *(motor.feedback().angle for motor in motors),
                        len(received),
                    ]
                )
    finally:
        if link is not None:
            link.close()
        if log_file is not None:
            log_file.close()

    summary = {
        "event": "sil_plant_summary",
        "steps": steps,
        "dt_us": args.dt_us,
        "sim_us": sim_us,
        "rx_frames": rx_frames,
        "offline": args.offline,
        "log": str(args.log) if args.log is not None else None,
        "final": {
            "cmd": commands,
            "rpm": [motor.rpm for motor in motors],
            "current": [motor.feedback().current for motor in motors],
        },
    }
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
