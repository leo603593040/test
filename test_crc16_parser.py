import unittest

from crc16_parser import CRC16Error, crc16_modbus, gen_parser


class CRC16Tests(unittest.TestCase):
    # 固定报文来自已知示例，避免用待测函数生成期望值。
    request = bytes.fromhex("01 03 00 00 00 0A C5 CD")

    def test_check_vector(self):
        self.assertEqual(crc16_modbus(b"123456789"), 0x4B37)

    def test_little_endian_crc(self):
        parse = gen_parser("request")
        for frame in (self.request, bytearray(self.request), self.request.hex()):
            with self.subTest(frame=frame):
                self.assertEqual(parse(frame)["crc"], 0xCDC5)

    def test_swapped_crc(self):
        with self.assertRaises(CRC16Error) as caught:
            gen_parser()(self.request[:-2] + bytes.fromhex("CD C5"))
        self.assertEqual(caught.exception.expected, 0xCDC5)
        self.assertEqual(caught.exception.received, 0xC5CD)

    def test_each_single_bit_error(self):
        parse = gen_parser()
        for bit in range(len(self.request) * 8):
            damaged = bytearray(self.request)
            damaged[bit // 8] ^= 1 << (bit % 8)
            with self.subTest(bit=bit), self.assertRaises(CRC16Error):
                parse(damaged)
        self.assertEqual(parse(self.request)["quantity"], 10)


if __name__ == "__main__":
    unittest.main()
