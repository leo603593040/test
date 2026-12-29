import unittest

from modbus_parser import crc16_modbus, gen_parser, parse_frame


def frame(body):
    """为结构测试附加正确 CRC，以便覆盖校验后的字段检查。"""
    data = bytes.fromhex(body)
    return data + crc16_modbus(data).to_bytes(2, "little")


class ModbusTests(unittest.TestCase):
    def test_known_crc(self):
        self.assertEqual(crc16_modbus(b"123456789"), 0x4B37)

    def test_known_request(self):
        result = gen_parser()("01 03 00 00 00 0A C5 CD")
        self.assertEqual(result, {
            "slave_address": 1, "function_code": 3, "data": "0000000a",
            "crc": 0xCDC5, "direction": "request", "start_address": 0,
            "quantity": 10,
        })

    def test_register_response(self):
        result = parse_frame("11 03 06 AE41 5652 4340 49AD")
        self.assertEqual(result["values"], [0xAE41, 0x5652, 0x4340])

    def test_bit_order(self):
        result = parse_frame(frame("01 02 01 05"))
        self.assertEqual(result["values"], [True, False, True] + [False] * 5)

    def test_ambiguous_direction(self):
        packet = frame("01 01 0300 0001")
        with self.assertRaisesRegex(ValueError, "方向"):
            parse_frame(packet)
        self.assertEqual(gen_parser("request")(packet)["start_address"], 768)
        self.assertEqual(gen_parser("response")(packet)["byte_count"], 3)

    def test_single_write(self):
        self.assertEqual(parse_frame(frame("01 05 0010 FF00"))["direction"], "unknown")
        self.assertEqual(parse_frame(frame("00 06 0001 1234"))["value"], 0x1234)

    def test_multiple_writes(self):
        coils = parse_frame(frame("01 0F 0001 0009 02 0101"))
        self.assertEqual(coils["values"], [True] + [False] * 7 + [True])
        registers = parse_frame(frame("01 10 0001 0002 04 0010 00FF"))
        self.assertEqual(registers["values"], [16, 255])
        self.assertEqual(parse_frame(frame("01 10 0001 0002"))["direction"], "response")

    def test_exception(self):
        result = parse_frame(frame("01 83 02"))
        self.assertEqual(result["exception_code"], 2)
        self.assertEqual(result["function_code"], 0x83)

    def test_custom_function(self):
        self.assertEqual(parse_frame(frame("01 41 AABB"))["data"], "aabb")

    def test_bad_crc(self):
        with self.assertRaisesRegex(ValueError, "CRC"):
            parse_frame("01 03 0000 000A CDC5")

    def test_invalid_frames(self):
        for packet in (b"", bytes(257), "XX", frame("F8 03 0000 0001"),
                       frame("01 04 FFFF 0002"), frame("01 03 0000 0000"),
                       frame("01 03 03 000102"), frame("01 05 0000 0001"),
                       frame("01 10 0000 0002 02 0001"), frame("01 83"),
                       frame("00 01 0000 0001"), frame("01 0F 0000 0001 01 FF")):
            with self.subTest(packet=packet), self.assertRaises(ValueError):
                parse_frame(packet)


if __name__ == "__main__":
    unittest.main()
