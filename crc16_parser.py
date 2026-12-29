"""解析单个完整的 Modbus RTU 帧。示例：
python3 crc16_parser.py "01 03 00 00 00 0A C5 CD"
"""

import argparse
import json
from struct import unpack, iter_unpack


def crc16_modbus(data: bytes) -> int:
    """计算 CRC-16/MODBUS，在线路上低字节先发送。"""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc


class CRC16Error(ValueError):
    """帧尾 CRC 与计算值不符，可通过属性读取两个数值。"""

    def __init__(self, expected: int, received: int):
        self.expected = expected
        self.received = received
        super().__init__(
            f"CRC 校验失败：计算值 0x{expected:04X}，接收值 0x{received:04X}"
        )


def _range(data, limit):
    # 地址和寄存器均为大端序，与 CRC 的顺序相反。
    if len(data) != 4:
        raise ValueError("地址和数量字段应共占 4 字节")
    start, quantity = unpack(">HH", data)
    if not 1 <= quantity <= limit or start + quantity > 65536:
        raise ValueError("数量或地址范围越界")
    return {"start_address": start, "quantity": quantity}


def _values(data, bits, quantity=None):
    if not data or not 1 <= data[0] <= 250 or data[0] != len(data) - 1:
        raise ValueError("数据字节数不匹配或超限")
    payload = data[1:]
    if bits:
        # 线圈从最低位开始排列。读响应不携带请求数量，保留末尾填充位。
        if quantity is None:
            quantity = len(payload) * 8
        if len(payload) != (quantity + 7) // 8:
            raise ValueError("线圈数量与字节数不匹配")
        if quantity % 8 and payload[-1] >> (quantity % 8):
            raise ValueError("线圈填充位必须为零")
        values = [bool(payload[i // 8] & (1 << (i % 8))) for i in range(quantity)]
    else:
        if len(payload) % 2 or (quantity is not None and len(payload) != quantity * 2):
            raise ValueError("寄存器数据长度错误")
        values = [value for (value,) in iter_unpack(">H", payload)]
    return {"byte_count": data[0], "values": values}


def _decode(function, data, direction):
    if function & 0x80:
        if direction == "request" or len(data) != 1:
            raise ValueError("异常响应方向或长度错误")
        return {"direction": "response", "exception_code": data[0]}

    if function in (1, 2, 3, 4):
        bits = function in (1, 2)
        if direction == "auto":
            # 3 个数据字节的位读取响应与读请求长度相同。
            if bits and len(data) == 4 and data[0] == 3:
                raise ValueError("帧方向有歧义，请指定 request 或 response")
            direction = "request" if len(data) == 4 else "response"
        if direction == "request":
            fields = _range(data, 2000 if bits else 125)
        else:
            fields = _values(data, bits)
    elif function in (5, 6):
        if len(data) != 4:
            raise ValueError("单写数据应为 4 字节")
        address, value = unpack(">HH", data)
        if function == 5 and value not in (0, 0xFF00):
            raise ValueError("非法线圈值")
        fields = {"address": address, "value": value}
        # 单写成功响应原样回显请求。
        if direction == "auto":
            direction = "unknown"
    elif function in (15, 16):
        bits = function == 15
        if direction == "auto":
            direction = "response" if len(data) == 4 else "request"
        fields = _range(data[:4], 1968 if bits else 123)
        if direction == "request":
            fields.update(_values(data[4:], bits, fields["quantity"]))
        elif len(data) != 4:
            raise ValueError("多写响应长度错误")
    else:
        # 其他功能码保留原始数据，供调用方扩展。
        fields = {}
        if direction == "auto":
            direction = "unknown"
    return {"direction": direction, **fields}


DIRECTIONS = ("auto", "request", "response")


def parse_frame(frame, direction="auto"):
    """接收 bytes、bytearray 或十六进制字符串，返回可序列化字典。"""
    if direction not in DIRECTIONS:
        raise ValueError("无效的帧方向")
    if isinstance(frame, str):
        frame = bytes.fromhex(frame)
    if not isinstance(frame, (bytes, bytearray)):
        raise TypeError("请输入二进制帧或十六进制字符串")
    if not 4 <= len(frame) <= 256:
        raise ValueError("RTU 帧长度应为 4 至 256 字节")
    # 先校验地址、功能码和全部数据，再解释字段，避免误解析损坏的帧。
    crc = int.from_bytes(frame[-2:], "little")
    expected = crc16_modbus(frame[:-2])
    if crc != expected:
        raise CRC16Error(expected, crc)
    slave, function = frame[:2]
    if slave > 247 or function in (0, 128):
        raise ValueError("无效的从站地址或功能码")
    if slave == 0:
        if direction == "response" or function & 0x80 or function in (1, 2, 3, 4):
            raise ValueError("广播地址不支持读请求或响应")
        direction = "request"
    data = frame[2:-2]
    return {
        "slave_address": slave,
        "function_code": function,
        "data": data.hex(),
        "crc": crc,
        **_decode(function, data, direction),
    }


def gen_parser(direction="auto"):
    """生成固定方向的解析器，例如 gen_parser("response")(frame)。"""
    if direction not in DIRECTIONS:
        raise ValueError("无效的帧方向")

    def parse(frame):
        return parse_frame(frame, direction)

    return parse


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("frame", help="十六进制完整帧，含 CRC")
    cli.add_argument("--direction", choices=DIRECTIONS, default="auto")
    args = cli.parse_args()
    try:
        print(json.dumps(gen_parser(args.direction)(args.frame), indent=2))
    except ValueError as error:
        cli.error(str(error))


if __name__ == "__main__":
    main()
