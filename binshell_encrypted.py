"""BinShell Encrypted v1 • Python 3.10+ with Tk
pip install cryptography pyserial pillow psutil
pyinstaller --onefile --windowed --exclude-module pkg_resources --exclude-module setuptools binshell_encrypted.py

Both peers enter the same fixed UTF-8 key. Only connection and path settings
are saved. TCP carries frames directly, XMODEM-CRC transports the same stream
in 128-byte packets followed by EOT. DONE carries the 16-byte source MD5.
The receiver re-reads the temporary file before publishing and returning a receipt.
"""
import binascii
import codecs
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import ipaddress
import json
import logging
import mimetypes
import os
from pathlib import Path, PureWindowsPath
import queue
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, ttk
from tkinter.scrolledtext import ScrolledText

import psutil
import serial
from serial.tools import list_ports
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from PIL import Image, ImageTk, ImageOps

BLOCK = 4096
MAGIC = b"\xb5\xb6"
META, DATA, DONE, SAVED = range(1, 5)
CONFIG = Path.home() / ".binshell_encrypted.json"
LOG = Path.home() / "binshell_encrypted.log"
HEADER = struct.Struct("!2sIB")
CRC = struct.Struct("!H")
LIMIT = {"TCP": 4 << 30, "XMODEM": 10 << 20}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    try:
        with path.open(encoding="utf8") as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return {}


def save(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False,
                                     encoding="utf8") as stream:
        json.dump(data, stream)
    os.replace(stream.name, path)


def safe_name(name):
    require(isinstance(name, str) and name and len(name.encode()) <= 255
            and not any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name)
            and not name.endswith((" ", ".")) and not PureWindowsPath(name).is_reserved()
            and name.casefold() != ".binshell", "文件名无效")
    return name

CAN = b"\x18"


class PeerCancelled(ConnectionError):
    pass


class FileRejected(ValueError):
    """The peer completed XMODEM and returned a negative receipt."""


class Link:
    def __init__(self, port, mode, stop):
        self.port = port
        self.serial = mode == "XMODEM"
        self.stop = stop

    def check(self):
        if self.stop.is_set():
            raise InterruptedError("已停止")

    def read(self, count, timeout=20):
        end = time.monotonic() + timeout
        result = bytearray()
        while len(result) < count:
            self.check()
            if time.monotonic() >= end:
                raise TimeoutError("等待对端超时")
            left = count - len(result)
            if self.serial:
                result.extend(self.port.read(left))
            else:
                try:
                    chunk = self.port.recv(left)
                except socket.timeout:
                    continue
                if not chunk:
                    raise ConnectionError("连接中断")
                result.extend(chunk)
        return bytes(result)

    def write(self, data):
        self.check()
        if self.serial:
            require(self.port.write(data) == len(data), "串口写入不完整")
        else:
            # Keep the socket's short timeout so Stop works under backpressure.
            pending = memoryview(data)
            deadline = time.monotonic() + 15
            while pending:
                self.check()
                try:
                    sent = self.port.send(pending)
                except socket.timeout:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("TCP 写入超时")
                    continue
                if not sent:
                    raise ConnectionError("连接中断")
                pending = pending[sent:]

    def control(self, timeout=120):
        # Interpret CAN only at a control boundary, never inside binary payloads.
        token = self.read(1, timeout)
        if token == CAN and self.read(1, 1) == CAN:
            raise PeerCancelled("对端已取消串口传输")
        return token

ACK, NAK, EOT, SOH = b"\x06", b"\x15", b"\x04", b"\x01"


def xretry(link, packet):
    for _ in range(10):
        link.write(packet)
        try:
            reply = link.control(5)
        except TimeoutError:
            continue
        if reply == ACK:
            return
        require(reply == NAK, "XMODEM 应答异常")
    raise ConnectionError("XMODEM 重试次数耗尽")


def xsend(link, number, chunk):
    index = number % 256
    data = chunk.ljust(128, b"\x1a")
    xretry(link, SOH + bytes([index, 255 - index]) + data +
           CRC.pack(binascii.crc_hqx(data, 0)))


def xreceive(link, number, ending=False):
    for _ in range(10):
        try:
            start = link.control(7)
            if ending and start == EOT:
                link.write(ACK)
                return
            if start != SOH:
                link.write(NAK)
                continue
            packet = link.read(132, 4)
        except TimeoutError:
            link.write(NAK)
            continue
        index, inverse = packet[:2]
        data = packet[2:130]
        if index + inverse == 255 and packet[130:] == CRC.pack(binascii.crc_hqx(data, 0)):
            if not ending and index == number % 256:
                link.write(ACK)
                return data
            # The last ACK may have been lost.
            if number > 1 and index == (number - 1) % 256:
                link.write(ACK)
                continue
        link.write(NAK)
    raise ConnectionError("XMODEM 接收失败")



class XStream:
    """Adapt the frame stream to a single XMODEM-CRC file."""
    def __init__(self, link):
        self.link = link
        self.number = 1
        self.buffer = bytearray()

    def write(self, data):
        self.buffer.extend(data)
        while len(self.buffer) >= 128:
            xsend(self.link, self.number, bytes(self.buffer[:128]))
            del self.buffer[:128]
            self.number += 1

    def read(self, count):
        while len(self.buffer) < count:
            self.buffer.extend(xreceive(self.link, self.number))
            self.number += 1
        result = bytes(self.buffer[:count])
        del self.buffer[:count]
        return result

    def finish(self, sending):
        if sending:
            if self.buffer:
                xsend(self.link, self.number, bytes(self.buffer))
            xretry(self.link, EOT)
        else:
            xreceive(self.link, self.number, ending=True)


def send_frame(stream, cipher, kind, data, context=b""):
    nonce = os.urandom(12)
    head = HEADER.pack(MAGIC, len(data) + 28, kind)
    frame = head + nonce + cipher.encrypt(nonce, data, head + context)
    stream.write(frame + CRC.pack(binascii.crc_hqx(frame, 0)))


def read_frame(stream, cipher, expected, context=b""):
    head = stream.read(HEADER.size, 300) if expected == SAVED else stream.read(HEADER.size)
    magic, length, kind = HEADER.unpack(head)
    require(magic == MAGIC and kind == expected and 28 <= length <= BLOCK + 28,
            "帧头、类型或长度无效")
    body = stream.read(length)
    require(stream.read(2) == CRC.pack(binascii.crc_hqx(head + body, 0)), "CRC16 校验失败")
    try:
        return cipher.decrypt(body[:12], body[12:], head + context)
    except InvalidTag as exc:
        raise ValueError("认证失败，请检查固定密钥和传输数据") from exc


def metadata_cipher(secret):
    # The receiver needs the encrypted filename before deriving the file key.
    return AESGCM(hmac.digest(secret, b"BinShell Encrypted v1 MD5 metadata", "sha256")[:16])


def file_cipher(secret, name):
    return AESGCM(hashlib.sha256(secret + name.encode("utf8")).digest()[:16])


def check_size(size, mode):
    require(0 <= size <= LIMIT[mode], f"{mode} 文件超限（串口 10 MiB，TCP 4 GiB）")


def transfer_blocks(stream, source, size, cipher, session, sending, emit):
    digest = hashlib.md5(usedforsecurity=False) if sending else None
    pos = 0
    last = 0
    while pos < size:
        length = min(BLOCK, size - pos)
        context = session + struct.pack("!Q", pos)
        if sending:
            data = source.read(length)
            require(len(data) == length, "源文件已改变")
            digest.update(data)
            send_frame(stream, cipher, DATA, data, context)
        else:
            data = read_frame(stream, cipher, DATA, context)
            require(len(data) == length, "数据块长度错误")
            source.write(data)
        pos += length
        now = time.monotonic()
        if now - last >= 0.1:
            emit("progress", pos * 99 / size)
            last = now
    if sending:
        return digest.digest()


def disk_md5(path, link):
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as stored:
        while chunk := stored.read(1 << 20):
            link.check()
            digest.update(chunk)
    return digest.digest()


def send_file(link, path, secret, mode, emit):
    name = safe_name(path.name)
    session = os.urandom(16)
    cipher = file_cipher(secret, name)
    with path.open("rb") as source:
        initial = os.fstat(source.fileno())
        size = initial.st_size
        check_size(size, mode)
        stream = link
        if link.serial:
            require(link.control(15) == b"C", "等待 XMODEM 握手失败")
            stream = XStream(link)
        metadata = session + struct.pack("!Q", size) + name.encode()
        send_frame(stream, metadata_cipher(secret), META, metadata)
        digest = transfer_blocks(stream, source, size, cipher, session, True, emit)
        require(not source.read(1) and os.fstat(source.fileno()).st_mtime_ns == initial.st_mtime_ns,
                "源文件已改变")
        send_frame(stream, cipher, DONE, digest, session)
        if link.serial:
            stream.finish(True)
    receipt = read_frame(link, cipher, SAVED, session)
    if receipt == b"BAD_MD5":
        raise FileRejected("接收端 MD5 校验失败，文件已丢弃")
    require(receipt == digest, "保存回执无效")
    emit("progress", 100)
    emit("log", f"发送完成  {name}  ({size:,} B)  MD5 {digest.hex()}")


def receive_file(link, folder, secret, mode, emit):
    stream = XStream(link) if link.serial else link
    metadata = read_frame(stream, metadata_cipher(secret), META)
    require(len(metadata) > 24, "文件信息无效")
    session, size = struct.unpack("!16sQ", metadata[:24])
    name = safe_name(metadata[24:].decode())
    check_size(size, mode)
    cipher = file_cipher(secret, name)
    target = folder / name
    require(not target.exists(), f"同名文件已存在  {name}")
    emit("log", f"接收中  {name}  ({size:,} B)")
    emit("progress", 0)
    temp = tempfile.NamedTemporaryFile(dir=folder, delete=False)
    try:
        with temp:
            transfer_blocks(stream, temp, size, cipher, session, False, emit)
            expected = read_frame(stream, cipher, DONE, session)
            if link.serial:
                stream.finish(False)
        emit("log", f"正在校验 MD5  {name}")
        actual = disk_md5(Path(temp.name), link)
        if actual != expected:
            Path(temp.name).unlink()
            emit("log", f"MD5 校验失败，已丢弃  {name}")
            send_frame(link, cipher, SAVED, b"BAD_MD5", session)
            return
        # Publish only authenticated files, without replacing a concurrent save.
        if os.name == "nt":
            os.rename(temp.name, target)
        else:
            os.link(temp.name, target)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    emit("progress", 100)
    emit("log", f"MD5 校验通过  {actual.hex()}  已保存  {target}")
    emit("preview", target)
    send_frame(link, cipher, SAVED, actual, session)


def run(config, sending, secret, stop, emit):
    mode = config["mode"]
    path = Path(config["source" if sending else "folder"])
    require(bool(secret), "请填写双方约定的固定密钥")
    if sending:
        require(path.is_file(), "请选择源文件")
        check_size(path.stat().st_size, mode)
    else:
        require(config["folder"] and path.is_dir(), "请选择输出目录")

    def session(port):
        link = Link(port, mode, stop)
        if sending:
            send_file(link, path, secret, mode, emit)
        else:
            receive_file(link, path, secret, mode, emit)

    if mode == "XMODEM":
        with serial.Serial(config["com"], int(config["baud"]), timeout=0.2,
                           write_timeout=5) as port:
            emit("log", "串口已打开  " + port.name)
            while not stop.is_set():
                try:
                    if not sending:
                        # Poll for a sender indefinitely without an idle timeout.
                        while not stop.is_set() and not port.in_waiting:
                            port.write(b"C")
                            stop.wait(1)
                        if stop.is_set():
                            return
                    session(port)
                    if sending:
                        return
                except (serial.SerialException, FileRejected):
                    raise
                except (ValueError, OSError) as exc:
                    if not isinstance(exc, PeerCancelled):
                        port.write(CAN * 2)
                    if sending or stop.is_set():
                        raise
                    emit("log", f"本次接收中止  {exc}")
                    stop.wait(1)
                    port.reset_input_buffer()
        return
    port = int(config["port"])
    require(0 < port <= 65535, "端口无效")
    if sending:
        address = str(ipaddress.IPv4Address(config["ip"]))
        with socket.create_connection((address, port), timeout=5) as conn:
            conn.settimeout(0.5)
            session(conn)
        return
    with socket.create_server((config["bind"], port)) as server:
        server.settimeout(0.5)
        while not stop.is_set():
            emit("log", f'等待连接  {config["bind"]}:{port}')
            while not stop.is_set():
                try:
                    conn, address = server.accept()
                    break
                except socket.timeout:
                    continue
            else:
                return
            with conn:
                conn.settimeout(0.5)
                emit("log", "连接来自  " + address[0])
                try:
                    session(conn)
                except Exception as exc:
                    emit("log", f"本次接收中止  {exc}")


def local_ips():
    return sorted({item.address for values in psutil.net_if_addrs().values()
                   for item in values if item.family == socket.AF_INET})


def scan_windows_lan():
    """Use the Windows ARP API on the local /24 or smaller on-link subnet."""
    import ctypes

    send_arp = ctypes.WinDLL("iphlpapi").SendARP
    send_arp.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                         ctypes.POINTER(ctypes.c_uint32)]

    def probe(address):
        mac = ctypes.create_string_buffer(8)
        length = ctypes.c_uint32(len(mac))
        return send_arp(socket.htonl(int(address)), 0, mac, ctypes.byref(length)) == 0

    targets = set()
    stats = psutil.net_if_stats()
    for name, entries in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        for entry in entries:
            if entry.family != socket.AF_INET or not entry.netmask:
                continue
            interface = ipaddress.IPv4Interface(f"{entry.address}/{entry.netmask}")
            if interface.ip.is_loopback or not interface.ip.is_private:
                continue
            prefix = max(24, interface.network.prefixlen)
            subnet = ipaddress.IPv4Network((interface.ip, prefix), strict=False)
            targets.update(host for host in subnet.hosts() if host != interface.ip)
    ordered = sorted(targets)
    with ThreadPoolExecutor(max_workers=32) as pool:
        return {str(ip) for ip, found in zip(ordered, pool.map(probe, ordered)) if found}


def neighbors():
    if os.name == "nt":
        output = subprocess.check_output(["arp.exe", "-a"], creationflags=subprocess.CREATE_NO_WINDOW,
                                         timeout=8)
    elif Path("/proc/net/arp").exists():
        output = Path("/proc/net/arp").read_bytes()
    else:
        output = subprocess.check_output(["arp", "-an"], timeout=8)
    addresses = set()
    for line in output.splitlines():
        if not re.search(rb"(?:[\da-fA-F]{2}[:-]){5}[\da-fA-F]{2}", line):
            continue
        match = re.search(rb"\b(?:\d{1,3}\.){3}\d{1,3}\b", line)
        if match:
            address = ipaddress.IPv4Address(match[0].decode())
            if not address.is_multicast and not address.is_reserved:
                addresses.add(str(address))
    return addresses


def preview_content(path):
    info = f"{path.name}    ·    {path.stat().st_size:,} B"
    try:
        with Image.open(path) as image:
            require(image.width * image.height <= 24_000_000, "图片过大，跳过缩略图")
            info += f"    ·    {image.width} × {image.height}    {image.format}"
            image.thumbnail((620, 170))
            return info, ImageOps.exif_transpose(image).copy()
    except (OSError, ValueError, Image.DecompressionBombError):
        pass
    with path.open("rb") as source:
        sample = source.read(16385)
    encodings = ["utf-16"] if sample.startswith((b"\xff\xfe", b"\xfe\xff")) else ["utf-8-sig", "gb18030"]
    for encoding in encodings:
        try:
            content = codecs.getincrementaldecoder(encoding)().decode(sample[:16384], len(sample) <= 16384)
            if all(ch.isprintable() or ch.isspace() for ch in content):
                return info, content + ("\n…（仅预览前 16 KiB）" if len(sample) > 16384 else "")
        except UnicodeError:
            continue
    kind = mimetypes.guess_type(path.name)[0] or "二进制文件"
    return info, f"类型    {kind}\n路径    {path}\n修改时间    {time.ctime(path.stat().st_mtime)}"


class App:
    def __init__(self, root):
        self.root = root
        root.title("BinShell Encrypted")
        root.geometry("820x740")
        root.minsize(700, 630)
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.busy = self.closing = False
        self.preview_id = 0
        defaults = dict(role="发送端", mode="TCP", ip="127.0.0.1", bind="0.0.0.0",
                        port="8888", com="COM3", baud="115200", source="", folder="")
        stored = load(CONFIG)
        if isinstance(stored, dict):
            defaults.update({k: v for k, v in stored.items() if k in defaults and isinstance(v, str)})
        self.values = {k: tk.StringVar(value=v) for k, v in defaults.items()}
        self.secret = tk.StringVar()
        logging.basicConfig(filename=LOG, encoding="utf8", level=logging.INFO,
                            format="%(asctime)s  %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
        frame = ttk.Frame(root, padding=(20, 14))
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(3, weight=2)
        frame.rowconfigure(6, weight=1)
        title = ttk.Frame(frame)
        title.grid(row=0, column=0, sticky="ew")
        ttk.Label(title, text="BinShell Encrypted", font=("Segoe UI", 17, "bold"),
                  foreground="#105475").pack(side="left")
        ttk.Label(title, text="AES-128-GCM  ·  MD5").pack(side="right")
        self.options = ttk.Frame(frame)
        self.options.grid(row=1, column=0, sticky="ew", pady=10)
        for key, choices in [("role", ("发送端", "接收端")), ("mode", ("TCP", "XMODEM"))]:
            for choice in choices:
                ttk.Radiobutton(self.options, text=choice, variable=self.values[key], value=choice,
                                command=self.refresh).pack(side="left", padx=(0, 16))
        self.limit = ttk.Label(self.options)
        self.limit.pack(side="right")
        self.fields = ttk.Frame(frame)
        self.fields.grid(row=2, column=0, sticky="ew")
        self.fields.columnconfigure(1, weight=1)
        box = ttk.LabelFrame(frame, text="文件预览", padding=8)
        box.grid(row=3, column=0, sticky="nsew", pady=8)
        self.info = ttk.Label(box, anchor="w", width=1)
        self.info.pack(fill="x")
        self.preview = ScrolledText(box, height=8, width=1, wrap="char", relief="flat", padx=6, pady=6)
        self.preview.pack(fill="both", expand=True)
        controls = ttk.Frame(frame)
        controls.grid(row=4, column=0, sticky="ew")
        self.action = ttk.Button(controls, command=self.launch)
        self.action.pack(side="left")
        self.cancel = ttk.Button(controls, text="停止", state="disabled", command=self.stop.set)
        self.cancel.pack(side="left", padx=8)
        self.progress = ttk.Progressbar(controls)
        self.progress.pack(side="left", fill="x", expand=True, padx=6)
        self.status = ttk.Label(controls, text="就绪", width=13, anchor="e")
        self.status.pack(side="right")
        bar = ttk.Frame(frame)
        bar.grid(row=5, column=0, sticky="ew", pady=(10, 3))
        ttk.Label(bar, text="传输日志").pack(side="left")
        ttk.Button(bar, text="导出日志", command=self.export).pack(side="right")
        self.logs = ScrolledText(frame, height=5, width=1, wrap="char", state="disabled",
                                 bg="#122736", fg="#dceaf0", relief="flat", padx=8, pady=5)
        self.logs.grid(row=6, column=0, sticky="nsew")
        self.refresh()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(60, self.poll)

    def log(self, message):
        logging.info("%s", message)
        self.logs.configure(state="normal")
        self.logs.insert("end", time.strftime("%Y-%m-%d %H:%M:%S  ") + message + "\n")
        self.logs.delete("1.0", "end-501lines")
        self.logs.see("end")
        self.logs.configure(state="disabled")

    def export(self):
        name = filedialog.asksaveasfilename(initialfile="BinShell.log", defaultextension=".log")
        if name:
            try:
                shutil.copyfile(LOG, name)
                self.log(f"已导出  {name}")
            except OSError as exc:
                self.log(str(exc))

    def refresh(self):
        for widget in self.fields.winfo_children():
            widget.destroy()
        self.sending = self.values["role"].get() == "发送端"
        tcp = self.values["mode"].get() == "TCP"
        self.limit.configure(text="上限 4 GiB" if tcp else "上限 10 MiB")
        self.action.configure(text="发送文件" if self.sending else "开始监听")
        self.path_key = "source" if self.sending else "folder"
        addr = "ip" if self.sending else "bind"
        label = "目标 IPv4" if self.sending else "监听 IPv4"
        ttk.Label(self.fields, text=label if tcp else "串口").grid(row=0, column=0, sticky="w")
        self.address = ttk.Combobox(self.fields, textvariable=self.values[addr if tcp else "com"])
        self.address.grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(self.fields, text="扫描 ARP" if tcp and self.sending else "刷新",
                   command=self.discover).grid(row=0, column=2)
        ttk.Label(self.fields, text="端口" if tcp else "波特率").grid(row=0, column=3, padx=6)
        number = ttk.Entry(self.fields, textvariable=self.values["port" if tcp else "baud"], width=10)
        number.grid(row=0, column=4)
        ttk.Label(self.fields, text="固定密钥").grid(row=1, column=0, sticky="w")
        ttk.Entry(self.fields, show="*", textvariable=self.secret).grid(
            row=1, column=1, padx=8, pady=8, sticky="ew")
        ttk.Label(self.fields, text="两端一致，仅本次运行有效").grid(row=1, column=2, columnspan=3)
        ttk.Label(self.fields, text="源文件" if self.sending else "输出目录").grid(row=2, column=0, sticky="w")
        ttk.Entry(self.fields, textvariable=self.values[self.path_key], state="readonly").grid(
            row=2, column=1, columnspan=3, sticky="ew", padx=8)
        ttk.Button(self.fields, text="浏览…", command=self.browse).grid(row=2, column=4)
        self.discover(False)
        self.show(self.values["source"].get() if self.sending else "")

    def discover(self, scan=True):
        if self.values["mode"].get() == "XMODEM":
            self.address.configure(values=[p.device for p in list_ports.comports()])
            return
        try:
            ips = local_ips()
        except OSError as exc:
            self.log(f"网卡枚举失败  {exc}")
            ips = ["127.0.0.1"]
        self.address.configure(values=ips if self.sending else ["0.0.0.0", *ips])
        if scan and self.sending:
            widget = self.address
            self.log("正在扫描本地 ARP…")

            def scan_table():
                try:
                    addresses = set(ips) | neighbors()
                    self.emit("addresses", (widget, sorted(addresses)))
                    if os.name == "nt":
                        addresses.update(scan_windows_lan())
                        self.emit("addresses", (widget, sorted(addresses)))
                except Exception as exc:
                    self.emit("log", f"读取 ARP 表失败  {exc}")

            threading.Thread(target=scan_table, daemon=True).start()

    def browse(self):
        path = filedialog.askopenfilename() if self.sending else filedialog.askdirectory()
        if path:
            self.values[self.path_key].set(path)
            if self.sending:
                self.show(path)

    def show(self, path):
        self.preview_id += 1
        current = self.preview_id
        self.render("正在读取…" if path else ("请选择源文件" if self.sending else "等待接收文件"), "")
        if path:
            def read():
                try:
                    result = preview_content(Path(path))
                except Exception as exc:
                    result = ("无法预览", str(exc))
                self.emit("content", (current, result))

            threading.Thread(target=read, daemon=True).start()

    def render(self, info, content):
        self.info.configure(text=info)
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.photo = None
        if isinstance(content, str):
            self.preview.insert("end", content)
        else:
            self.photo = ImageTk.PhotoImage(content)
            self.preview.image_create("end", image=self.photo)
        self.preview.configure(state="disabled")

    def persist(self):
        config = {k: v.get() for k, v in self.values.items()}
        try:
            save(CONFIG, config)
        except OSError as exc:
            self.log(f"配置保存失败  {exc}")
        return config

    def set_busy(self, busy):
        self.busy = busy
        for widget in self.options.winfo_children() + self.fields.winfo_children() + [self.action]:
            widget.state(["disabled" if busy else "!disabled"])
        self.cancel.state(["!disabled" if busy else "disabled"])
        state = "发送中" if self.sending else "监听中"
        self.status.configure(text=state if busy else "就绪")

    def emit(self, kind, data):
        self.events.put((kind, data))

    def launch(self):
        config = self.persist()
        secret = self.secret.get().encode()
        self.stop.clear()
        self.progress["value"] = 0
        self.set_busy(True)
        self.log("开始发送  " + config["source"] if self.sending else "启动接收监听")

        def worker():
            try:
                run(config, self.sending, secret, self.stop, self.emit)
            except Exception as exc:
                if not self.stop.is_set():
                    self.emit("log", f"传输失败  {exc}")
            finally:
                self.emit("idle", None)

        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == "log":
                self.log(value)
            elif kind == "progress":
                self.progress["value"] = value
            elif kind == "preview":
                self.show(value)
            elif kind == "content" and value[0] == self.preview_id:
                self.render(*value[1])
            elif kind == "addresses" and value[0] is self.address:
                self.address.configure(values=value[1])
                self.log(f"本机和 ARP 表共发现 {len(value[1])} 个 IPv4 地址")
            elif kind == "idle":
                self.set_busy(False)
                if self.stop.is_set():
                    self.log("已停止")
        if self.closing and not self.busy:
            self.root.destroy()
        else:
            self.root.after(60, self.poll)

    def close(self):
        self.persist()
        self.closing = True
        self.stop.set()


if __name__ == "__main__":
    window = tk.Tk()
    App(window)
    window.mainloop()
