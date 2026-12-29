import filecmp
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

import binshell

SCRIPT = Path(__file__).with_name("binshell.py")


class BinShellTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "transfer.bin"
        self.output = self.root / "out"

    def cli(self, *args, expected=0):
        result = subprocess.run(
            [sys.executable, SCRIPT, *args], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, expected, result.stderr)
        if expected:
            self.assertTrue(result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        return result.stdout

    def round_trip(self, source):
        self.cli("pack", source, self.archive)
        self.cli("unpack", self.archive, self.output)
        restored = self.output / source.name
        self.assertEqual(source.stat().st_size, restored.stat().st_size)
        self.assertTrue(filecmp.cmp(source, restored, shallow=False))

    def test_layout_and_info(self):
        source = self.root / "中文 #1!.txt"
        source.write_bytes(b"123456789")
        self.round_trip(source)
        name = source.name.encode()
        header = b"BSH1\x01\x00" + len(name).to_bytes(2, "little") + name
        header += (9).to_bytes(8, "little") + bytes.fromhex("26 39 f4 cb")
        self.assertEqual(self.archive.read_bytes(), header + source.read_bytes())
        self.archive.write_bytes(header)
        info = self.cli("info", self.archive)
        for value in (source.name, "9 bytes", "CBF43926"):
            self.assertIn(value, info)

    def test_empty(self):
        source = self.root / "empty"
        source.touch()
        self.round_trip(source)

    def test_large(self):
        source = self.root / "large"
        block = bytes(range(256)) * 4096
        with source.open("wb") as stream:
            for _ in range(100):
                stream.write(block)
        self.round_trip(source)

    def test_bad_container(self):
        source = self.root / "file"
        source.write_bytes(b"content")
        self.cli("pack", source, self.archive)
        data = self.archive.read_bytes()
        for bad in (b"X" + data[1:], data[:4] + b"\x02" + data[5:],
                    data[:6], data[:10], data[:21], data[:-1], data + b"x",
                    data[:8] + b"../x" + data[12:]):
            with self.subTest(bad=bad):
                self.archive.write_bytes(bad)
                self.cli("unpack", self.archive, self.output, expected=1)
                self.assertFalse(self.output.exists())
                self.assertFalse((self.root / "x").exists())

    def test_crc_preserves_destination(self):
        source = self.root / "original"
        source.write_bytes(b"abc")
        self.cli("pack", source, self.archive)
        self.archive.write_bytes(self.archive.read_bytes()[:-1] + b"d")
        self.cli("unpack", self.archive, self.output, expected=1)
        self.assertFalse(self.output.exists())
        self.cli("unpack", self.archive, self.root, expected=1)
        self.assertEqual(source.read_bytes(), b"abc")

    @unittest.skipIf(sys.platform == "win32", "POSIX permissions")
    def test_private_output(self):
        source = self.root / "private"
        source.write_bytes(b"secret")
        self.archive.touch(mode=0o600)
        self.cli("pack", source, self.archive)
        self.cli("unpack", self.archive, self.output)
        for path in (self.archive, self.output / source.name):
            self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_windows_aliases(self):
        with patch("binshell.Path", PureWindowsPath), patch("binshell.os.name", "nt"):
            for name in ("report.", "report ", "report:part"):
                with self.assertRaises(ValueError):
                    binshell.validate_name(name)

    def test_invalid_header_names(self):
        for name in (b"", b".", b"..", b"dir/file", b"a\0b"):
            with self.subTest(name=name):
                prefix = b"BSH1\x01\x00" + len(name).to_bytes(2, "little")
                self.archive.write_bytes(prefix + name + bytes(12))
                self.cli("info", self.archive, expected=1)
                self.cli("unpack", self.archive, self.output, expected=1)
                self.assertFalse(self.output.exists())

    def test_info_foreign_filename(self):
        self.archive.write_bytes(b"BSH1\x01\x00\x03\x00a:b" + bytes(12))
        with patch("binshell.Path", PureWindowsPath), patch("binshell.os.name", "nt"):
            with patch("builtins.print") as output:
                binshell.info(self.archive)
            self.assertIn("a:b", output.call_args.args[0])

    def test_missing(self):
        self.cli("pack", self.root / "missing", self.archive, expected=1)
        self.cli("unpack", self.archive, self.output, expected=1)


if __name__ == "__main__":
    unittest.main()
