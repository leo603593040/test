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