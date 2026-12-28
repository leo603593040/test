import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import psutil
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints

import storage

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
RoomId = Annotated[int, Field(gt=0, le=2**63 - 1)]
Cursor = Annotated[float, Query(ge=0, allow_inf_nan=False, description="Unix 秒，开区间")]
Limit = Annotated[int, Query(ge=1, le=1000)]


class Registration(BaseModel):
    username: Name
    display_name: Name


class User(Registration):
    id: int
    online: bool
    last_seen: float


class NewRoom(BaseModel):
    name: Name


class Room(NewRoom):
    id: int


class Outgoing(BaseModel):
    user: Name
    content: str = Field(min_length=1, max_length=65536, pattern=r"\S")
    type: Literal["text", "file", "system"] = "text"
    room_id: RoomId = 1


class Message(Outgoing):
    id: int
    timestamp: float


@asynccontextmanager
async def lifespan(app):
    await asyncio.to_thread(storage.initialize)
    app.state.publish_lock = asyncio.Lock()
    yield


app = FastAPI(title="聊天室中继站", lifespan=lifespan,
              description="实时推送见 /ws?user=用户名&room_id=1，帧格式同 Message。")
clients: dict[WebSocket, tuple[str | None, int | None]] = {}


@app.middleware("http")
async def curl_json(request: Request, call_next):
    # curl -d defaults to form encoding even when the payload is JSON.
    if request.url.path == "/send" and request.headers.get("content-type", "").startswith(
        "application/x-www-form-urlencoded"
    ):
        headers = [(k, v) for k, v in request.scope["headers"] if k != b"content-type"]
        request.scope["headers"] = headers + [(b"content-type", b"application/json")]
    return await call_next(request)


def online_names():
    return {name for name, _ in clients.values() if name}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(Path(__file__).parent / "static/index.html")


@app.post("/register")
async def register(data: Registration) -> User:
    row = await asyncio.to_thread(storage.register, data.username, data.display_name)
    return User(**row, online=data.username in online_names())


@app.get("/users")
async def users() -> list[User]:
    rows = await asyncio.to_thread(storage.users)
    online = online_names()
    return [User(**row, online=row["username"] in online) for row in rows]


@app.get("/rooms")
def rooms() -> list[Room]:
    return storage.rooms()


@app.post("/rooms", status_code=201)
def create_room(data: NewRoom) -> Room:
    room = storage.create_room(data.name)
    if not room:
        raise HTTPException(409, "房间名已存在")
    return room


@app.get("/feed")
def feed(since: Cursor = 0, room_id: RoomId | None = None, limit: Limit = 200) -> list[Message]:
    if room_id is not None and not storage.room_exists(room_id):
        raise HTTPException(404, "房间不存在")
    return storage.feed(since, room_id, limit)


@app.get("/rooms/{id}/messages")
def history(id: RoomId, since: Cursor = 0, limit: Limit = 200) -> list[Message]:
    return feed(since, id, limit)


async def push(ws, message):
    try:
        await asyncio.wait_for(ws.send_json(message), timeout=2)
    except (OSError, RuntimeError, WebSocketDisconnect, asyncio.TimeoutError):
        clients.pop(ws, None)
        try:
            await ws.close(code=1013)
        except (OSError, RuntimeError, WebSocketDisconnect):
            pass


@app.post("/send")
async def send(data: Outgoing) -> Message:
    async with app.state.publish_lock:
        message = await asyncio.to_thread(storage.save, **data.model_dump())
        if message is None:
            raise HTTPException(404, "房间不存在")
        await asyncio.gather(*(push(ws, message) for ws, (_, room) in clients.items()
                               if room is None or room == data.room_id))
        return message


@app.websocket("/ws")
async def subscribe(ws: WebSocket, user: Name | None = None, room_id: RoomId | None = None):
    if room_id is not None and not await asyncio.to_thread(storage.room_exists, room_id):
        await ws.close(code=1008)
        return
    if user:
        await asyncio.to_thread(storage.register, user)
    await ws.accept()
    clients[ws] = (user, room_id)
    try:
        while (await ws.receive())["type"] != "websocket.disconnect":
            pass
    finally:
        clients.pop(ws, None)
        if user:
            await asyncio.to_thread(storage.register, user)


@app.get("/ping")
def ping():
    return {"status": "ok", "members": storage.counts()["members"]}


@app.get("/health")
async def health():
    counts, cpu = await asyncio.gather(asyncio.to_thread(storage.counts),
                                       asyncio.to_thread(psutil.cpu_percent, 0.1))
    return {"status": "ok", **counts, "online": len(online_names()),
            "cpu_percent": cpu, "memory_percent": psutil.virtual_memory().percent}
