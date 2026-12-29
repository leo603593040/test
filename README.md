# BinShell Transfer v1

两台电脑各运行一次同一个脚本，选择「发送」或「接收」。支持 Python 3.8+ 和 tkinter。TCP 只用标准库。串口另需 pyserial。

```sh
# 仅串口模式需要
python -m pip install pyserial

# 两端启动
python binshell_transfer.py
```

Windows 安装 Python 时勾选 Tcl/Tk。Ubuntu 可安装 python3-tk。传输只需复制 binshell_transfer.py，它内置兼容 BSH1 v1 的流式解包逻辑。准备测试容器时可使用本分支的 binshell.py。

```sh
mkdir send
python binshell.py pack "数据 01.txt" send/one.bin
python binshell.py pack "报告.pdf" send/two.bin
```

## 发送与接收

1. 接收端选「接收」，浏览选择专用输出目录。TCP 填监听端口（默认 8888），串口选本机 COM 口和波特率（默认 115200，8N1）。点「开始监听」。
2. 发送端选同一种方式。TCP 填接收机 IPv4 地址和端口，同机测试用 127.0.0.1。串口使用相连的串口对，两端波特率一致。选择 send 文件夹，程序列出当前层全部 .bin，按文件名排序。点「开始发送」。
3. 发送端先扫描容器并计算 CRC32。接收端滚动核对列表中的容器名和原文件名后点「确认接收」。拒绝会终止本批次。接收端会覆盖输出目录中的同名文件，请在可信网络或直连串口使用。TCP 监听所有 IPv4 接口，协议没有身份认证和加密。
4. 进度条显示当前文件，列表显示各文件状态。接收端先写入临时容器，验证容器 CRC32 后流式解包，再验证 BSH1 载荷长度和 CRC32，通过后原子替换目标。以「已还原」和「发送完成」为准。失败时查看日志，修复问题后重新发起传输。接收端可继续等待下一批。
5. 点「停止」结束发送或监听。列表保留中断时的显示进度，实际恢复位置由双方状态协商。串口传输中主动停止会发送两个 CAN 通知对端。启动传输或关闭窗口时将两种角色的配置保存到用户主目录的 .binshell_transfer.json。

## 限制和续传

- 每个容器含头部最多 10 MiB（串口）或 4 GiB（TCP）。清单 JSON 最多 1 MiB。批次内还原名称须唯一，文件名应符合 Windows 规则且 UTF-8 编码不超过 255 字节。
- 发送目录和输出目录均需可写，分别在 .binshell 子目录存放 send_state.json 和 recv_state.json，格式为文件名到字节数的映射。配套的 *_files.json 记录文件身份。接收目录需为临时容器及还原文件留足空间。
- 中途停止、断线或 Ctrl+C 后，保留原文件、目录和 .binshell。重新启动接收监听，发送端选择原目录并点「断点续传」，接收端再次确认。点「开始发送」会从头传。请避免多个实例同时写同一目录。
- TCP 取双方记录与临时文件长度的共同安全位置，向下对齐至 4096 字节。前 64 KiB 每块记录，此后每 64 KiB 记录一次。中断时可能重发尚未共同记录的部分。串口按文件续传，中断文件从头重发。双方通过清单核对文件身份，接收端仅跳过状态已完成且还原文件长度和 CRC32 仍匹配的项目。

## 线协议

控制帧和 TCP 数据帧均使用大端序。帧头 B5 B6，4 字节数据区长度，1 字节类型，数据区，2 字节 CRC16-XMODEM（初值 0，覆盖帧头至数据区末尾）。控制数据使用 UTF-8 JSON，块号和整文件 CRC32 使用 4 字节无符号整数。

| 类型 | 内容 |
| --- | --- |
| 01 HANDSHAKE_REQ | 数组，每项含 name、size、target、crc、payload_crc |
| 02 HANDSHAKE_ACK | ok 和可选 reason |
| 07 RESUME_REQ | resume 与 offsets 字节数映射 |
| 08 RESUME_ACK | 接收端认可的字节数映射 |
| 03 FILE_START | 单项清单及总块数 blocks |
| 04 DATA_BLOCK | 从 0 开始的块号及至多 4096 字节数据 |
| 05 FILE_DONE | 整个容器的 CRC32，还原成功后原值回传 |
| 06 FILE_ERROR | 错误原因字符串 |

串口批次开始时发送端发 C，接收端回 C，再交换控制帧。每个 FILE_START 后接收端发 C 请求 XMODEM-CRC 数据，替代 04 帧。使用 SOH、从 1 起循环的块号及反码、128 字节数据（末块补 1A）、数据 CRC16。ACK 确认，NAK 或超时重发，每块最多尝试 10 次，EOT/ACK 结束。批次控制帧需要两端运行本程序。

---

# BinShell v1

用 Python 3.8+ 标准库将单个文件封装为 BSH1 容器，保留文件名和原始字节，不压缩、不加密。

## 用法

```sh
python binshell.py pack "数据 01.txt" transfer.bin
python binshell.py info transfer.bin
python binshell.py unpack transfer.bin restored
python test_binshell.py
```

打包时只保存文件名，输出文件的父目录需已存在。解包自动创建输出目录，示例还原为 `restored/数据 01.txt`。成功时会替换同名目标文件。输入和输出指向同一文件时会报错。

`info` 只读头部，显示文件名、字节数和十六进制 CRC32。解包检查头部、载荷长度和 CRC32，校验失败时保留原有文件。CRC32 仅覆盖载荷，无法检测所有头部改动，例如等长替换合法文件名。命令成功返回 0，失败返回非零并向标准错误输出原因。

打包和解包都会将完整载荷读入内存。测试包含 100 MiB 文件，请预留超过 300 MiB 临时磁盘空间。

## 容器格式

偏移和长度均以字节计，整数均为无符号小端序。

| 偏移 | 长度 | 内容 |
| --- | --- | --- |
| 0 | 4 | ASCII 魔数 `BSH1` |
| 4 | 2 | 版本 1 |
| 6 | 2 | UTF-8 文件名字节数 N |
| 8 | N | UTF-8 文件名，不含目录 |
| 8+N | 8 | 原始文件字节数 S |
| 16+N | 4 | 原始内容的 `zlib.crc32` |
| 20+N | S | 原始文件内容 |
