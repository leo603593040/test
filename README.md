# 回声 · 聊天室中继站

面向可信网络的单进程聊天室。用户名由客户端声明，任何能访问服务的人都可以使用已有用户名、修改显示名、读取房间和发送系统消息。房间是公开频道。

## 启动

在解压得到的 chatroom 目录执行（Python 3.10+，Linux/macOS）：

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --port 19999
```

打开 http://localhost:19999/ 。浏览器自动分配访客名并在本地保存，点击右上角切换用户名。选择或新建房间，Enter 发送，Shift+Enter 换行。成员列表显示全站在线用户，每 5 秒刷新。断线后自动重连并补拉记录。

如需局域网访问，在可信网络中追加 `--host 0.0.0.0`。保持单 worker，在线状态和推送连接由当前进程管理。默认数据库为程序旁的 chatroom.db，可用环境变量 CHATROOM_DB 指向可写目录中的持久化文件。备份运行中的数据库请使用 SQLite 的 .backup 命令。重启时在线状态由新连接重新建立。

## Docker Compose 部署（可选）

安装 Docker 和 Compose 后，在 chatroom 目录执行以下命令。请先释放宿主机端口 19999。

```sh
docker compose up -d --build --wait
curl http://127.0.0.1:19999/ping
docker compose ps
```

默认仅本机可访问。需要局域网访问时，将 docker-compose.yml 端口映射中的 127.0.0.1 改为宿主机的局域网 IP，再执行上述启动命令。使用 `docker compose logs -f relay` 查看日志。

数据库位于独立的 history 命名卷中，与直接运行 Python 时的数据库分开。使用 `docker compose down` 停止并移除容器，保留数据卷。在同一目录重新启动即可读取原有记录。`docker compose down -v` 会删除包括消息和用户在内的全部卷数据。

## 接入

交互文档 http://localhost:19999/docs ，机器可读规范 http://localhost:19999/openapi.json 。

```sh
curl localhost:19999/ping
curl -X POST localhost:19999/send -d '{"user":"test","content":"hello"}'
curl localhost:19999/feed
curl -H 'Content-Type: application/json' localhost:19999/register -d '{"username":"test","display_name":"测试员"}'
curl -H 'Content-Type: application/json' localhost:19999/rooms -d '{"name":"讨论组"}'
curl 'localhost:19999/rooms/1/messages?since=0&limit=100'
```

POST 使用 JSON。/send 也接受 curl -d 默认请求头下的 JSON。名称会去除首尾空白，长度 1–64。参数错误返回 422，房间不存在返回 404，房间重名返回 409。

| 方法和路径 | 输入与结果 |
| --- | --- |
| POST /send | 必填 user、content（1–65536 字符，需包含非空白字符）。type 默认 text，可选 file（内容为文件名或链接，按文本显示）、system。room_id 默认 1。自动登记新用户，返回已保存消息。 |
| GET /feed | 返回按时间升序排列的消息数组。默认所有房间，可选 room_id。 |
| POST /register | username、display_name。相同用户名更新显示名，返回用户。 |
| GET /users | 返回用户数组，每项含 id、username、display_name、online、last_seen（最近登记、发消息、连接或断开时间，Unix 秒）。 |
| GET /rooms | 返回房间数组，每项含 id 和 name。大厅 id 为 1。 |
| POST /rooms | 传 name，返回新房间，状态码 201。 |
| GET /rooms/{id}/messages | 与 /feed 相同的分页规则，仅返回指定房间。 |
| GET /ping | status 为 ok，members 为已登记用户总数。 |
| GET /health | status、members、messages（总消息数）、online（在线人数）、cpu_percent 和 memory_percent（系统使用率百分比）。 |

消息示例（发送响应、历史数组元素和 WebSocket 帧结构相同）：

```json
{"id":1,"room_id":1,"user":"test","content":"hello","type":"text","timestamp":1798458000.123456}
```

两个历史接口均接受 since（Unix 秒，默认 0，仅取严格大于该值的消息）与 limit（1–1000，默认 200）。按查询范围分别保存最后一条的 timestamp，保留小数精度。满页时继续拉取。

## WebSocket

连接 ws://localhost:19999/ws?user=test&room_id=1 。user 可省略，匿名订阅不计入在线人数。带用户名连接会自动登记，最后一个同名连接断开后离线。省略 room_id 则接收所有房间。服务端只推送新消息，每条一个 JSON 文本帧，发送走 HTTP。为避免断线漏读，先连接，再通过历史接口补拉，按 id 去重。

在一个终端运行以下命令，再从另一个终端执行上面的发送示例：

```sh
python -m websockets 'ws://localhost:19999/ws?user=reader&room_id=1'
```
