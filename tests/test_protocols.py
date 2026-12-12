import unittest

from irsimulator.protocols import decode_nec, decode_sony12, encode_nec, encode_sony12


class ProtocolTests(unittest.TestCase):
    def test_nec_round_trip(self) -> None:
        pulses = encode_nec(0x20, 0x12)
        frame = decode_nec(pulses)
        self.assertEqual((frame.address, frame.command), (0x20, 0x12))

    def test_sony_round_trip(self) -> None:
        pulses = encode_sony12(0x05, 0x15)
        frame = decode_sony12(pulses)
        self.assertEqual((frame.address, frame.command), (0x05, 0x15))

    def test_nec_rejects_corrupt_complement(self) -> None:
        pulses = encode_nec(0x20, 0x12)
        pulses[4] *= 3
        with self.assertRaises(ValueError):
            decode_nec(pulses)

    def test_encoder_rejects_out_of_range_values(self) -> None:
        with self.assertRaises(ValueError):
            encode_nec(256, 0)
        with self.assertRaises(ValueError):
            encode_sony12(0, 128)


if __name__ == "__main__":
    unittest.main()

