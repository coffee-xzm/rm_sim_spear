from __future__ import annotations

import unittest

from plant.can_codec import (
    C620_COMMAND_MAX,
    clamp_command,
    command_to_current,
    current_to_command,
    decode_c620_currents,
    decode_c620_feedback,
    encode_c620_currents,
    encode_c620_feedback,
)


class C620CodecTest(unittest.TestCase):
    def test_current_frame_round_trip(self) -> None:
        commands = (0, 1, -1, 12000)
        raw = encode_c620_currents(commands)
        self.assertEqual(len(raw), 8)
        self.assertEqual(decode_c620_currents(raw), commands)

    def test_current_frame_is_big_endian(self) -> None:
        raw = encode_c620_currents((0x1234, 0, 0, 0))
        self.assertEqual(raw[:2], b"\x12\x34")

    def test_command_is_clamped(self) -> None:
        self.assertEqual(clamp_command(99999), C620_COMMAND_MAX - 1)
        self.assertEqual(clamp_command(-99999), -C620_COMMAND_MAX)
        self.assertEqual(command_to_current(0), 0.0)
        self.assertAlmostEqual(command_to_current(C620_COMMAND_MAX - 1), 20.0, places=2)
        self.assertEqual(current_to_command(20.0), C620_COMMAND_MAX - 1)

    def test_feedback_round_trip(self) -> None:
        raw = encode_c620_feedback(angle=4096, rpm=-1234, current=5678, temperature=42)
        feedback = decode_c620_feedback(raw)
        self.assertEqual(feedback.angle, 4096)
        self.assertEqual(feedback.rpm, -1234)
        self.assertEqual(feedback.current, 5678)
        self.assertEqual(feedback.temperature, 42)

    def test_feedback_rejects_short_payload(self) -> None:
        with self.assertRaises(ValueError):
            decode_c620_feedback(b"\x00" * 7)


if __name__ == "__main__":
    unittest.main()
