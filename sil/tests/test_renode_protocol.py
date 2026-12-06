from __future__ import annotations

import struct
import unittest

from plant.renode_plant import (
    pack_can,
    pack_run,
    pack_step_done,
    unpack_record,
)


class RenodeProtocolTest(unittest.TestCase):
    def test_can_record_round_trip(self) -> None:
        raw = pack_can(0x201, b"\x01\x02\x03\x04\x05\x06\x07\x08")
        self.assertEqual(len(raw), 13)
        can_id, data = unpack_record(raw)
        self.assertEqual(can_id, 0x201)
        self.assertEqual(data, b"\x01\x02\x03\x04\x05\x06\x07\x08")

    def test_run_record_is_little_endian(self) -> None:
        can_id, data = unpack_record(pack_run(1000))
        self.assertEqual(can_id, 0xFFFF0010)
        self.assertEqual(struct.unpack("<I", data[:4])[0], 1000)

    def test_step_done_carries_virtual_time(self) -> None:
        can_id, data = unpack_record(pack_step_done(123456))
        self.assertEqual(can_id, 0xFFFF00AD)
        self.assertEqual(struct.unpack("<Q", data[:8])[0], 123456)

    def test_invalid_can_id_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            pack_can(0x800, b"\x00")


if __name__ == "__main__":
    unittest.main()
