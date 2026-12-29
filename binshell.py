"""Pack and unpack BSH1 single-file containers."""

import os
import struct
import sys
import zlib
from pathlib import Path

MAGIC = b"BSH1"
VERSION = 1
PREFIX = struct.Struct("<4sHH")
METADATA = struct.Struct("<QI")
USAGE = """Usage:
  python binshell.py pack <input> <output.bin>
  python binshell.py unpack <input.bin> <output_dir>
  python binshell.py info <input.bin>"""


def validate_name(name):
    if Path(name).name != name:
        raise ValueError("Invalid filename")
    if os.name == "nt" and (
        ":" in name or name.endswith((" ", ".")) or Path(name).is_reserved()
    ):
        raise ValueError("Invalid Windows filename")


def read_exact(stream, length):
    data = stream.read(length)
    if len(data) != length:
        raise ValueError("Truncated container header")
    return data


def read_header(stream):
    magic, version, length = PREFIX.unpack(read_exact(stream, PREFIX.size))
    if magic != MAGIC:
        raise ValueError("Invalid magic (expected BSH1)")
    if version != VERSION:
        raise ValueError(f"Unsupported version: {version}")
    name = read_exact(stream, length).decode("utf-8")
    if name in ("", ".", "..") or "\0" in name or "/" in name:
        raise ValueError("Invalid container filename")
    size, crc = METADATA.unpack(read_exact(stream, METADATA.size))
    return name, size, crc


def write_output(source, target, header, payload):
    if target.exists() and target.samefile(source):
        raise ValueError("Input and output refer to the same file")
    # Publish only a complete file, without following a destination symlink.
    temp = target.with_name(".binshell-" + os.urandom(16).hex())
    def private_opener(path, flags):
        return os.open(path, flags, 0o600)

    stream = open(temp, "xb", opener=private_opener)
    try:
        with stream:
            stream.write(header)
            stream.write(payload)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def pack(source, target):
    name = source.name.encode("utf-8")
    if len(name) > 65535:
        raise ValueError("Filename exceeds 65535 UTF-8 bytes")
    payload = source.read_bytes()
    header = PREFIX.pack(MAGIC, VERSION, len(name)) + name
    header += METADATA.pack(len(payload), zlib.crc32(payload))
    write_output(source, target, header, payload)


def unpack(source, directory):
    with source.open("rb") as stream:
        name, size, crc = read_header(stream)
        validate_name(name)
        payload = stream.read()
    if len(payload) != size:
        raise ValueError(f"Payload size mismatch: expected {size}, got {len(payload)}")
    if zlib.crc32(payload) != crc:
        raise ValueError("CRC32 mismatch")
    directory.mkdir(parents=True, exist_ok=True)
    write_output(source, directory / name, b"", payload)


def info(source):
    with source.open("rb") as stream:
        name, size, crc = read_header(stream)
    print(f"Filename: {name!r}\nSize: {size} bytes\nCRC32: {crc:08X}")


def main(args):
    if args in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    try:
        if len(args) == 3 and args[0] == "pack":
            pack(Path(args[1]), Path(args[2]))
        elif len(args) == 3 and args[0] == "unpack":
            unpack(Path(args[1]), Path(args[2]))
        elif len(args) == 2 and args[0] == "info":
            info(Path(args[1]))
        else:
            print(USAGE, file=sys.stderr)
            return 2
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
