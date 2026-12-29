"""兼容原有 Modbus RTU 导入路径及命令行入口。"""

from crc16_parser import CRC16Error, DIRECTIONS, crc16_modbus, gen_parser, main, parse_frame

__all__ = ["CRC16Error", "DIRECTIONS", "crc16_modbus", "gen_parser", "parse_frame"]


if __name__ == "__main__":
    main()
