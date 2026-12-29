"""BinShell Transfer v1. Python 3.8+, optional pyserial."""
import binascii
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import queue
import socket
import struct
import tempfile
import threading
import time
import zlib

HELLO, ACCEPT, START, DATA, DONE, ERROR, RESUME, OFFSET = range(1, 9)
HEADER = struct.Struct("!2sIB")
UINT = struct.Struct("!I")
CRC = struct.Struct("!H")
LIMIT = {"TCP": 4 << 30, "XMODEM": 10 << 20}
CONFIG = Path.home() / ".binshell_transfer.json"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    try:
        with path.open(encoding="utf8") as stream:
            return json.load(stream)
    except FileNotFoundError:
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


def header(stream):
    magic, version, length = struct.unpack("<4sHH", stream.read(8))
    require(magic == b"BSH1" and version == 1, "无效 BSH1 文件")
    name = safe_name(stream.read(length).decode())
    size, crc = struct.unpack("<QI", stream.read(12))
    require(stream.tell() + size == os.fstat(stream.fileno()).st_size, "容器长度错误")
    return name, size, crc


def checksum(stream, check, output=None):
    crc = 0
    while True:
        check()
        data = stream.read(1 << 20)
        if not data:
            return crc
        crc = zlib.crc32(data, crc)
        if output is not None:
            output.write(data)


def unpack(part, target, check):
    with part.open("rb") as source:
        name, _, crc = header(source)
        require(name == target.name, "还原文件名与清单不符")
        temp = part.with_suffix(".tmp")
        try:
            with temp.open("wb") as output:
                require(checksum(source, check, output) == crc, "BSH1 CRC32 错误")
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)


def validate(files, mode):
    require(isinstance(files, list) and files, "清单为空")
    names, outputs = set(), set()
    for item in files:
        name = safe_name(item["name"]).casefold()
        target = safe_name(item["target"]).casefold()
        require(name.endswith(".bin") and name not in names and target not in outputs,
                "文件类型错误或文件名重复")
        names.add(name)
        outputs.add(target)
        require(type(item["size"]) is int and 20 < item["size"] <= LIMIT[mode],
                f"{name} 大小不符合 {mode} 限制")
        for key in ("crc", "payload_crc"):
            require(type(item[key]) is int and 0 <= item[key] < 2**32, "CRC 无效")


def scan(folder):
    return sorted(p for p in folder.iterdir() if p.is_file()
                  and not p.is_symlink() and p.suffix.lower() == ".bin")


def manifest(folder, mode, check):
    files = []
    for path in scan(folder):
        size = path.stat().st_size
        require(size <= LIMIT[mode], f"{path.name} 超过 {mode} 大小限制")
        with path.open("rb") as source:
            name, _, payload_crc = header(source)
            source.seek(0)
            files.append(dict(name=path.name, size=size, target=name,
                              payload_crc=payload_crc, crc=checksum(source, check)))
    validate(files, mode)
    return files


CAN = b"\x18"


class PeerCancelled(ConnectionError):
    pass


class Link:
    def __init__(self, port, mode, stop):
        self.port = port
        self.serial = mode == "XMODEM"
        self.block = 128 if self.serial else 4096
        self.stop = stop
        self.active = False

    def check(self):
        if self.stop.is_set():
            raise InterruptedError("已停止")

    def read(self, count, timeout=120):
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

    def send(self, kind, value):
        data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
        require(len(data) <= 2**20, "清单过大")
        frame = HEADER.pack(b"\xb5\xb6", len(data), kind) + data
        self.write(frame + CRC.pack(binascii.crc_hqx(frame, 0)))

    def control(self, timeout=120):
        # Interpret CAN only at a control boundary, never inside binary payloads.
        token = self.read(1, timeout)
        if token == CAN and self.read(1, 1) == CAN:
            raise PeerCancelled("对端已取消串口传输")
        return token

    def receive(self, expected):
        if self.serial:
            first = self.control(600)
            # Re-ACK a repeated EOT if the original ACK was lost.
            while expected == DONE and first == EOT:
                self.write(ACK)
                first = self.control()
            head = first + self.read(HEADER.size - 1)
        else:
            head = self.read(HEADER.size, 600)
        magic, length, kind = HEADER.unpack(head)
        require(magic == b"\xb5\xb6" and length <= 2**20, "帧头错误")
        data = self.read(length)
        require(self.read(2) == CRC.pack(binascii.crc_hqx(head + data, 0)), "帧 CRC16 错误")
        if kind == ERROR:
            raise ValueError(json.loads(data))
        require(kind == expected, "消息顺序错误")
        return data if kind in (DATA, DONE) else json.loads(data)


class State:
    def __init__(self, folder, sending):
        self.root = folder / ".binshell"
        require(not self.root.is_symlink(), "状态目录不能是链接")
        self.root.mkdir(exist_ok=True, mode=0o700)
        role = "send" if sending else "recv"
        self.path = self.root / (role + "_state.json")
        self.meta = self.root / (role + "_files.json")
        self.counts = load(self.path)
        self.files = load(self.meta)

    def record(self, item, count):
        name = item["name"]
        self.counts[name] = count
        save(self.path, self.counts)
        if self.files.get(name) != item:
            self.files[name] = item
            save(self.meta, self.files)

    def offset(self, item, proposed, link, part, target):
        name, size = item["name"], item["size"]
        if self.files.get(name) != item:
            return 0
        saved = self.counts.get(name, 0)
        if saved == size and target.is_file() and not target.is_symlink():
            if target.stat().st_size == size - 20 - len(target.name.encode()):
                with target.open("rb") as output:
                    if checksum(output, link.check) == item["payload_crc"]:
                        return size
        if link.serial or not part.exists():
            return 0
        count = min(saved, proposed, size - 1, part.stat().st_size)
        return count // link.block * link.block


def checkpoint(pos, size):
    # Keep short transfers resumable and bound JSON writes on large files.
    return pos < size and (pos < 65536 or pos % 65536 == 0)


def start_info(item, block):
    return dict(item, blocks=(item["size"] + block - 1) // block)


def send_batch(link, folder, files, resume, report):
    state = State(folder, True)
    if link.serial:
        link.active = True
        link.write(b"C")
        require(link.control() == b"C", "串口握手失败")
    link.send(HELLO, files)
    ack = link.receive(ACCEPT)
    require(ack["ok"], ack.get("reason", "拒绝接收"))
    offsets = {}
    for item in files:
        name = item["name"]
        offsets[name] = state.counts.get(name, 0) if state.files.get(name) == item else 0
    link.send(RESUME, dict(resume=resume, offsets=offsets))
    accepted = link.receive(OFFSET)
    for item in files:
        name, size = item["name"], item["size"]
        pos = accepted[name]
        require(type(pos) is int and 0 <= pos <= size and
                (pos == size or (pos % link.block == 0 and (not link.serial or not pos)))
                and (resume or not pos), "断点无效")
        state.record(item, pos)
        if pos == size:
            report(item, pos, "已跳过")
            continue
        report(item, pos, "发送中")
        link.send(START, start_info(item, link.block))
        with (folder / name).open("rb") as stream:
            stream.seek(pos)
            if link.serial:
                require(link.control() == b"C", "未收到 XMODEM 请求")
            while pos < size:
                length = min(link.block, size - pos)
                chunk = stream.read(length)
                require(len(chunk) == length, "源文件已变更")
                index = pos // link.block
                if link.serial:
                    xsend(link, index + 1, chunk)
                else:
                    link.send(DATA, UINT.pack(index) + chunk)
                pos += length
                if not link.serial and checkpoint(pos, size):
                    state.record(item, pos)
                report(item, pos, "发送中")
        if link.serial:
            xretry(link, EOT)
        crc = UINT.pack(item["crc"])
        link.send(DONE, crc)
        require(link.receive(DONE) == crc, "接收确认错误")
        state.record(item, size)
        report(item, size, "发送完成")


def receive_batch(link, folder, confirm, report):
    if link.serial:
        require(link.control(float("inf")) == b"C", "等待串口握手")
        link.active = True
        link.write(b"C")
    files = link.receive(HELLO)
    try:
        validate(files, "XMODEM" if link.serial else "TCP")
        require(confirm(files), "接收方拒绝")
        state = State(folder, False)
    except Exception as exc:
        link.send(ACCEPT, dict(ok=False, reason=str(exc)))
        raise
    link.send(ACCEPT, dict(ok=True))
    try:
        receive_files(link, folder, files, state, report)
    except PeerCancelled:
        raise
    except Exception as exc:
        try:
            link.send(ERROR, str(exc))
        except OSError:
            pass
        raise


def receive_files(link, folder, files, state, report):
    request = link.receive(RESUME)
    offsets = {}
    pending = []
    for item in files:
        name, size = item["name"], item["size"]
        part = state.root / (hashlib.sha256(name.encode()).hexdigest() + ".part")
        target = folder / item["target"]
        require(not part.is_symlink() and not part.with_suffix(".tmp").is_symlink(),
                "临时文件不能是链接")
        proposed = request["offsets"][name]
        require(type(proposed) is int and 0 <= proposed <= size, "断点无效")
        pos = state.offset(item, proposed, link, part, target) if request["resume"] else 0
        offsets[name] = pos
        if pos == size:
            report(item, size, "已跳过")
        else:
            pending.append((item, part, target, pos))
    link.send(OFFSET, offsets)
    for item, part, target, pos in pending:
        require(link.receive(START) == start_info(item, link.block), "文件与清单不符")
        size = item["size"]
        state.record(item, pos)
        report(item, pos, "接收中")
        with part.open("r+b" if pos else "wb") as stream:
            stream.truncate(pos)
            stream.seek(pos)
            if link.serial:
                link.write(b"C")
            while pos < size:
                index = pos // link.block
                length = min(link.block, size - pos)
                if link.serial:
                    chunk = xreceive(link, index + 1)[:length]
                else:
                    data = link.receive(DATA)
                    require(len(data) == length + 4 and data[:4] == UINT.pack(index),
                            "块长度或序号错误")
                    chunk = data[4:]
                stream.write(chunk)
                pos += length
                if not link.serial and checkpoint(pos, size):
                    stream.flush()
                    state.record(item, pos)
                report(item, pos, "接收中")
            if link.serial:
                xreceive(link, index + 2, ending=True)
        crc = link.receive(DONE)
        try:
            with part.open("rb") as source:
                require(crc == UINT.pack(item["crc"]) == UINT.pack(checksum(source, link.check)),
                        "文件 CRC32 错误")
            unpack(part, target, link.check)
        except ValueError:
            state.record(item, 0)
            raise
        state.record(item, size)
        part.unlink()
        link.send(DONE, crc)
        report(item, size, "已还原")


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


def run(config, sending, resume, stop, emit, confirm):
    folder = Path(config["folder"]).expanduser().resolve()
    mode = config["mode"]
    last = 0

    def check():
        if stop.is_set():
            raise InterruptedError("已停止")

    def report(item, pos, status):
        nonlocal last
        now = time.monotonic()
        if pos in (0, item["size"]) or now - last >= 0.1:
            emit("progress", (item, pos, status))
            last = now

    if sending:
        emit("log", "正在检查清单与 CRC32")
        files = manifest(folder, mode, check)
        emit("list", files)
    else:
        folder.mkdir(parents=True, exist_ok=True)

    def session(port):
        link = Link(port, mode, stop)
        try:
            if sending:
                emit("log", "等待接收端确认清单")
                send_batch(link, folder, files, resume, report)
            else:
                receive_batch(link, folder, confirm, report)
        except Exception:
            emit("interrupted", "已暂停" if stop.is_set() else "已中断")
            if link.serial and link.active and stop.is_set():
                # Link.write checks the local stop flag, but the peer needs CAN.
                port.write(CAN * 2)
            raise
        emit("log", "批次完成")

    if mode == "XMODEM":
        import serial
        with serial.Serial(config["com"], int(config["baud"]), timeout=0.25,
                           write_timeout=30) as port:
            while not stop.is_set():
                emit("log", "串口已打开 " + config["com"])
                try:
                    session(port)
                except (ValueError, TimeoutError, ConnectionError, KeyError,
                        TypeError, struct.error) as exc:
                    if sending:
                        raise
                    emit("log", f"本批次中止 {exc}")
                if sending:
                    break
        return
    port = int(config["port"])
    require(0 < port <= 65535, "端口无效")
    if sending:
        socket.inet_pton(socket.AF_INET, config["ip"])
        with socket.create_connection((config["ip"], port), timeout=5) as conn:
            conn.settimeout(0.5)
            session(conn)
        return
    with socket.create_server(("", port)) as server:
        server.settimeout(0.5)
        while not stop.is_set():
            emit("log", f"等待 TCP 连接，端口 {port}")
            while not stop.is_set():
                try:
                    conn, address = server.accept()
                    break
                except socket.timeout:
                    continue
            else:
                break
            with conn:
                conn.settimeout(0.5)
                emit("log", "连接来自 " + address[0])
                try:
                    session(conn)
                except Exception as exc:
                    emit("log", f"本批次中止 {exc}")


def main():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from tkinter.scrolledtext import ScrolledText

    root = tk.Tk()
    root.title("BinShell Transfer v1")
    root.geometry("780x650")
    root.minsize(650, 550)
    pane = ttk.Frame(root, padding=16)
    pane.pack(fill="both", expand=True)
    pane.columnconfigure(1, weight=1)
    pane.rowconfigure(5, weight=1)
    roles = ("发送", "接收")
    role = tk.StringVar(value=roles[0])
    defaults = dict(mode="TCP", ip="127.0.0.1", port="8888", com="COM3",
                    baud="115200", folder=str(Path.home() / "Desktop"))
    try:
        settings = load(CONFIG)
    except (OSError, ValueError):
        settings = {}
    original = settings.copy()

    def persist():
        # Two local windows may have loaded the same earlier settings.
        try:
            current = load(CONFIG)
        except ValueError:
            current = {}
        for key, values in settings.items():
            if values != original.get(key, defaults):
                current[key] = values
        save(CONFIG, current)
        original.update(settings)

    fields = {key: tk.StringVar() for key in defaults}
    events = queue.Queue()
    stop = threading.Event()
    controls = []
    rows = {}
    busy = False

    def remember(widget):
        controls.append(widget)
        return widget

    bar = ttk.Frame(pane)
    bar.grid(row=0, columnspan=3, sticky="ew", pady=6)
    ttk.Label(bar, text="BinShell Transfer v1", font=("TkDefaultFont", 15, "bold")).pack(side="left")
    for label in roles:
        remember(ttk.Radiobutton(bar, text=label, variable=role, value=label,
                                 command=lambda: switch())).pack(side="left", padx=14)
    for mode in LIMIT:
        remember(ttk.Radiobutton(bar, text=mode, variable=fields["mode"], value=mode,
                                 command=lambda: protocol())).pack(side="right", padx=6)

    network = ttk.Frame(pane)
    serial_box = ttk.Frame(pane)
    for frame in (network, serial_box):
        frame.grid(row=1, columnspan=3, sticky="w", pady=10)

    def field(frame, label, key, choices=None):
        ttk.Label(frame, text=label).pack(side="left")
        if choices is None:
            widget = ttk.Entry(frame, textvariable=fields[key], width=18)
        else:
            widget = ttk.Combobox(frame, textvariable=fields[key], values=choices, width=14)
        remember(widget).pack(side="left", padx=10)
        return widget

    ip = field(network, "目标 IP", "ip")
    field(network, "端口", "port")
    com = field(serial_box, "COM 口", "com", [])
    field(serial_box, "波特率", "baud", [9600, 19200, 38400, 57600, 115200, 230400])

    def protocol():
        if fields["mode"].get() == "TCP":
            serial_box.grid_remove()
            network.grid()
            ip.state(["disabled" if role.get() == roles[1] else "!disabled"])
        else:
            network.grid_remove()
            serial_box.grid()
            try:
                from serial.tools import list_ports
                com.configure(values=[p.device for p in list_ports.comports()])
            except ImportError:
                log("串口需要 python -m pip install pyserial")

    def browse():
        path = filedialog.askdirectory()
        if path:
            fields["folder"].set(path)
            refresh()

    directory = ttk.Label(pane)
    directory.grid(row=2, column=0)
    entry = remember(ttk.Entry(pane, textvariable=fields["folder"]))
    entry.grid(row=2, column=1, sticky="ew", padx=8)
    entry.bind("<Return>", lambda event: refresh())
    remember(ttk.Button(pane, text="浏览…", command=browse)).grid(row=2, column=2)
    count = ttk.Label(pane)
    count.grid(row=3, columnspan=3, sticky="w", pady=6)
    table = ttk.Treeview(pane, columns=("name", "size", "status"), show="headings", height=8)
    for key, label, width in zip(table["columns"], ("容器 → 还原文件", "字节", "状态"), (340, 110, 140)):
        table.heading(key, text=label)
        table.column(key, width=width)
    table.grid(row=5, columnspan=3, sticky="nsew")
    scroll = ttk.Scrollbar(pane, command=table.yview)
    scroll.grid(row=5, column=2, sticky="nse")
    table.configure(yscrollcommand=scroll.set)
    progress = ttk.Progressbar(pane)
    progress.grid(row=6, columnspan=3, sticky="ew", pady=10)
    actions = ttk.Frame(pane)
    actions.grid(row=7, columnspan=3, sticky="w")
    logs = ScrolledText(pane, height=8, state="disabled")
    logs.grid(row=8, columnspan=3, sticky="ew", pady=12)

    def log(line):
        logs.configure(state="normal")
        logs.insert("end", time.strftime("%H:%M:%S  ") + line + "\n")
        logs.see("end")
        logs.configure(state="disabled")

    def display(files):
        rows.clear()
        table.delete(*table.get_children())
        progress["value"] = 0
        count.configure(text=f"{len(files)} 个 .bin 文件")
        for item in files:
            name = item["name"]
            title = name + (" → " + item["target"] if "target" in item else "")
            rows[name] = table.insert("", "end", values=(title, f'{item["size"]:,}', "等待中"))

    def refresh():
        if busy:
            return
        files = []
        if role.get() == roles[0]:
            try:
                files = [dict(name=p.name, size=p.stat().st_size)
                         for p in scan(Path(fields["folder"].get()).expanduser())]
            except OSError as exc:
                log(str(exc))
        display(files)

    active_role = None

    def switch():
        nonlocal active_role
        if active_role:
            settings[active_role] = {key: var.get() for key, var in fields.items()}
        active_role = role.get()
        sending = role.get() == roles[0]
        for key, value in defaults.items():
            fields[key].set(settings.get(role.get(), {}).get(key, value))
        directory.configure(text="发送目录" if sending else "输出目录")
        start.configure(text="开始发送" if sending else "开始监听")
        resume.state(["!disabled" if sending else "disabled"])
        protocol()
        refresh()

    def emit(kind, data):
        events.put((kind, data))

    pending_answer = None

    def respond(accepted):
        nonlocal pending_answer
        if pending_answer is not None:
            pending_answer.put(accepted)
            pending_answer = None
        approval.grid_remove()

    def confirm(files):
        answer = queue.Queue()
        emit("confirm", (files, answer))
        while not stop.is_set():
            try:
                return answer.get(timeout=0.2)
            except queue.Empty:
                pass
        return False

    def launch(retry=False):
        nonlocal busy
        config = {k: v.get().strip() for k, v in fields.items()}
        if not config["folder"]:
            log("请选择目录")
            return
        sending = role.get() == roles[0]
        settings[role.get()] = config
        try:
            persist()
        except OSError as exc:
            log(str(exc))
            return
        stop.clear()
        busy = True
        for widget in controls:
            widget.state(["disabled"])
        cancel.state(["!disabled"])

        def worker():
            try:
                run(config, sending, retry, stop, emit, confirm)
            except Exception as exc:
                emit("log", f"传输中止 {exc}")
            finally:
                emit("idle", None)

        threading.Thread(target=worker, daemon=True).start()

    start = remember(ttk.Button(actions, command=launch))
    resume = remember(ttk.Button(actions, text="断点续传", command=lambda: launch(True)))
    cancel = ttk.Button(actions, text="停止", command=stop.set, state="disabled")
    for button in (start, resume, cancel):
        button.pack(side="left", padx=5)

    approval = ttk.Frame(pane)
    approval.grid(row=4, columnspan=3, sticky="ew", pady=5)
    prompt = ttk.Label(approval)
    prompt.pack(side="left")
    ttk.Button(approval, text="拒绝", command=lambda: respond(False)).pack(side="right")
    ttk.Button(approval, text="确认接收", command=lambda: respond(True)).pack(side="right", padx=6)
    approval.grid_remove()

    def poll():
        nonlocal busy, pending_answer
        for _ in range(100):
            if events.empty():
                break
            kind, data = events.get()
            if kind == "log":
                log(data)
            elif kind == "list":
                display(data)
            elif kind == "confirm":
                files, pending_answer = data
                display(files)
                total = sum(item["size"] for item in files)
                prompt.configure(text=f"共 {total:,} 字节，确认后将覆盖同名文件")
                approval.grid()
                log("请核对清单并确认接收")
            elif kind == "interrupted":
                for row in rows.values():
                    status = table.set(row, "status")
                    if status.startswith(("发送中", "接收中", "等待中")):
                        _, _, percent = status.partition(" ")
                        table.set(row, "status", f"{data} {percent}")
            elif kind == "progress":
                item, pos, status = data
                row = rows[item["name"]]
                percent = pos * 100 / item["size"]
                progress["value"] = percent
                table.set(row, "status", f"{status} {percent:.1f}%")
                table.see(row)
                if status in ("发送完成", "已跳过", "已还原"):
                    log(f'{item["name"]} {status} ({pos:,} B)')
            elif kind == "idle":
                respond(False)
                busy = False
                for widget in controls:
                    widget.state(["!disabled"])
                cancel.state(["disabled"])
                if role.get() == roles[1]:
                    resume.state(["disabled"])
                protocol()
                if stop.is_set():
                    log("已停止")
        root.after(60, poll)

    def close():
        stop.set()
        if busy:
            root.after(100, close)
        else:
            settings[role.get()] = {key: var.get() for key, var in fields.items()}
            try:
                persist()
            except OSError as exc:
                messagebox.showerror("配置保存失败", str(exc))
            root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    switch()
    poll()
    try:
        root.mainloop()
    finally:
        stop.set()


if __name__ == "__main__":
    main()
