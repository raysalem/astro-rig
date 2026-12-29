"""HTTP routes, the status and hold-to-move WebSocket, and starting the server on this computer only."""
from __future__ import annotations

import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from html import escape
from importlib.util import find_spec
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from astro_rig.session.place import Site
from astro_rig.session.session import Session
from astro_rig.session.storage import SetupExists
from astro_rig.session.worker import SessionError

from .guard import SUBPROTOCOL, Guard

HOST, PORT = "127.0.0.1", 8765
STATIC = Path(__file__).parent / "static"
CHECK_S, REPEAT_S = 0.1, 1.0       # look for a changed status this often; repeat an unchanged one
TAKEN_OVER = 4001                  # close code: another page has the controls now


class Connect(BaseModel):
    device: Literal["mount", "camera"]


class Settings(BaseModel):
    changes: dict[str, str]


class SetupName(BaseModel):
    name: str = Field(max_length=100)
    replace: bool = False


class Where(BaseModel):
    lat_deg: float
    lon_deg: float
    height_m: float = 0.0


class Target(BaseModel):
    name: str = Field(max_length=100)


class QueueTarget(BaseModel):
    name: str = Field(max_length=100)
    minutes: float
    shutter: str | None = Field(None, max_length=20)


class QueueList(BaseModel):
    text: str = Field(max_length=10_000)
    minutes: float
    shutter: str | None = Field(None, max_length=20)


class OwnObjects(BaseModel):
    text: str = Field(max_length=20_000)


class QueueRow(BaseModel):
    id: int


class Align(BaseModel):
    low_deg: float | None = None


class Toward(BaseModel):
    az_deg: float | None                         # as the mount shows it; null: all around


class DefaultValues(BaseModel):
    """What is left out stays as it is."""
    camera_points: Literal["forward", "up"] | None = None
    stands: Literal["level", "wedge"] | None = None
    lowest_deg: float | None = None              # null: what suits the lens
    photos: Literal[3, 4, 5, 7, 9] | None = None
    setup: str | None = Field(None, max_length=100)


class Choice(BaseModel):
    n: int
    use: bool | None


class Photos(BaseModel):
    shutter: str | None = None
    count: int


def create_app(session: Session, version: str, port: int = PORT) -> FastAPI:
    token = secrets.token_urlsafe(32)
    run_id = secrets.token_hex(4)          # lets an open page notice that the server was restarted
    page: WebSocket | None = None          # the one page that has the controls
    page_html = (STATIC / "index.html").read_text(encoding="utf-8")
    for mark, value in (("%TOKEN%", token), ("%RUN%", run_id), ("%VERSION%", version)):
        page_html = page_html.replace(mark, escape(value))

    @asynccontextmanager
    async def life(_app):
        asyncio.get_running_loop().set_exception_handler(_loop_problem)
        yield
        await asyncio.to_thread(session.close)

    app = FastAPI(lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.token = token
    app.add_middleware(Guard, token=token, port=port)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def status() -> dict:
        return {"type": "status", "version": version, "run": run_id, **session.snapshot()}

    @app.exception_handler(SessionError)
    async def refused(_request, exc: SessionError):
        return JSONResponse({"error": str(exc), "exists": isinstance(exc, SetupExists)}, 409)

    # -- reading ----------------------------------------------------------------------------------

    @app.get("/")
    async def index():
        return HTMLResponse(page_html)

    @app.get("/api/status")
    async def get_status():
        return Response(json.dumps(status(), default=str), media_type="application/json")

    @app.get("/api/live.jpg")
    async def live(after: int = 0):
        """The newest live frame, or 204 when there is none newer than `after`."""
        frame = session.live_frame()
        if frame is None or frame[0] == after:
            return Response(status_code=204)
        return Response(frame[1], media_type="image/jpeg", headers={"X-Frame": str(frame[0])})

    @app.get("/api/photos/{pid}.jpg")
    async def photo(pid: int):
        jpeg = await asyncio.to_thread(session.photos.get, pid)      # it may have to be made first
        return Response(jpeg, media_type="image/jpeg") if jpeg else Response(status_code=404)

    @app.get("/api/sequence")
    async def sequence():
        """Every photo of the sequence; the status has only the last ones."""
        return session.sequence.listing()

    @app.get("/api/objects")
    async def objects(q: str = ""):
        """What the text finds; without one, what is well placed now."""
        return {"objects": await asyncio.to_thread(session.list_objects, q[:100])}

    @app.get("/api/objects/own")
    async def own_objects():
        return {"text": await asyncio.to_thread(session.own_objects)}

    # -- acting -----------------------------------------------------------------------------------

    @app.post("/api/stop")
    async def stop():
        """confirmed: true, false, or null when no mount is connected."""
        return {"confirmed": await asyncio.wrap_future(session.stop("STOP was pressed."))}

    @app.post("/api/connect", status_code=202)
    async def connect(body: Connect):
        await asyncio.to_thread(session.connect, body.device)
        return {}

    @app.post("/api/mount/confirm-level")
    async def confirm_level():
        session.confirm_level()
        return {}

    @app.post("/api/setup/start", status_code=202)
    async def setup():
        session.start_setup()
        return {}

    @app.post("/api/mount/calibrate", status_code=202)
    async def calibrate():
        session.start_calibration()
        return {}

    @app.post("/api/mount/confirm-camera")
    async def confirm_camera():
        session.confirm_camera()
        return {}

    @app.post("/api/camera/settings")
    async def settings(body: Settings):
        return {"settings": await asyncio.wrap_future(session.change_settings(body.changes))}

    @app.post("/api/setups/save")
    async def save_setup(body: SetupName):
        return {"name": await asyncio.to_thread(session.save_setup, body.name, body.replace)}

    @app.post("/api/setups/apply")
    async def apply_setup(body: SetupName):
        return {"settings": await asyncio.wrap_future(session.apply_setup(body.name))}

    @app.post("/api/align/toward")
    async def toward(body: Toward):
        session.set_toward(body.az_deg)
        return {}

    @app.post("/api/align/south")
    async def south():
        session.confirm_south()
        return {}

    @app.post("/api/align/{action}", status_code=202)
    async def align(action: Literal["start", "retry", "skip", "cancel"], body: Align | None = None):
        if action == "start":
            session.start_alignment(body.low_deg if body else None)
        elif action == "cancel":
            session.stop("Alignment was stopped.")
        else:
            session.alignment.answer(action)
        return {}

    @app.post("/api/defaults")
    async def defaults(body: DefaultValues):
        given = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None or k == "lowest_deg"}
        await asyncio.to_thread(session.save_defaults, given)
        return {}

    @app.post("/api/site")
    async def site(body: Where):
        await asyncio.to_thread(session.set_site, Site(body.lat_deg, body.lon_deg, body.height_m))
        return {}

    @app.post("/api/time/confirm")
    async def confirm_time():
        session.confirm_time()
        return {}

    @app.post("/api/object/start", status_code=202)
    async def start_object(body: Target):
        await asyncio.to_thread(session.start_centring, body.name)
        return {}

    @app.post("/api/follow/{action}", status_code=202)
    async def follow(action: Literal["start", "stop"]):
        if action == "start":
            session.start_following()
        else:
            session.stop_following()
        return {}

    @app.post("/api/photos/start", status_code=202)
    async def start_photos(body: Photos):
        await asyncio.to_thread(session.start_photos, body.shutter, body.count)
        return {}

    @app.post("/api/photos/cancel", status_code=202)
    async def cancel_photos():
        session.cancel_photos()
        return {}

    @app.post("/api/queue/add")
    async def add_target(body: QueueTarget):
        await asyncio.to_thread(session.add_target, body.name, body.minutes, body.shutter)
        return {}

    @app.post("/api/queue/list")
    async def add_targets(body: QueueList):
        return {"added": await asyncio.to_thread(session.add_targets, body.text, body.minutes, body.shutter)}

    @app.post("/api/objects/own")
    async def set_own_objects(body: OwnObjects):
        return {"objects": await asyncio.to_thread(session.set_own_objects, body.text)}

    @app.post("/api/queue/row/{action}")
    async def change_target(action: Literal["remove", "up", "down", "again"], body: QueueRow):
        queue = session.queue
        await asyncio.to_thread({"remove": queue.remove, "again": queue.again, "up": lambda n: queue.move(n, -1),
                                 "down": lambda n: queue.move(n, 1)}[action], body.id)
        return {}

    @app.post("/api/queue/{action}", status_code=202)
    async def run_queue(action: Literal["start", "skip", "stop", "clear"]):
        if action == "stop":
            session.stop("The queue was stopped.")
        else:
            await asyncio.to_thread({"start": session.start_queue, "skip": session.skip_target,
                                     "clear": session.queue.clear_ended}[action])
        return {}

    @app.post("/api/stack/choose", status_code=202)
    async def choose_photo(body: Choice):
        session.stacking.choose(body.n, body.use)
        return {}

    # -- status and hold-to-move --------------------------------------------------------------------

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        nonlocal page
        await sock.accept(subprotocol=SUBPROTOCOL)
        old, page = page, sock
        if old is not None:
            session.page_gone("The page was opened a second time.")
            session.set_live(False)
        session.set_page_open(True)
        sending = asyncio.Lock()

        async def send(message: dict) -> None:
            async with sending:
                await sock.send_text(json.dumps(message, default=str))

        async def push() -> None:
            last, sent = None, 0.0
            clock = asyncio.get_running_loop().time
            while True:
                now = status()
                if now != last or clock() - sent >= REPEAT_S:
                    await send(now)
                    last, sent = now, clock()
                await asyncio.sleep(CHECK_S)

        pusher = None
        try:
            if old is not None:
                await _close_quietly(old, TAKEN_OVER)
            pusher = asyncio.create_task(push())
            while True:
                message = json.loads(await sock.receive_text())
                if page is not sock:
                    break
                try:
                    _act(session, sock, message)
                except SessionError as exc:
                    await send({"type": "refused", "message": str(exc)})
        except WebSocketDisconnect:
            pass
        except (ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            await _close_quietly(sock, 1003)
        finally:
            if pusher:
                pusher.cancel()
            if page is sock:
                page = None
                session.set_page_open(False)     # first: the queue must not set off after this stop
                session.page_gone()
                session.set_live(False)

    return app


def _loop_problem(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    """Asyncio on Windows prints a traceback when a browser closes a connection first. Only that is left out."""
    if (isinstance(context.get("exception"), ConnectionResetError)
            and "_call_connection_lost" in repr(context.get("handle"))):
        return
    loop.default_exception_handler(context)


def _act(session: Session, sock: WebSocket, m: dict) -> None:
    kind = m["type"]
    if kind == "held":
        session.held(sock, m["press"])
    elif kind == "hold":
        session.hold(sock, m["press"], m["az"], m["alt"], m["speed"])
    elif kind == "release":
        session.release(sock)
    elif kind == "stop":
        session.stop("STOP was pressed.")
    elif kind == "live":
        session.set_live(m["on"] is True)
    else:
        raise ValueError(kind)


async def _close_quietly(sock: WebSocket, code: int) -> None:
    try:
        await sock.close(code)
    except (RuntimeError, WebSocketDisconnect):
        pass                                # already closed


def stop_when_closed(stop) -> object:
    """Windows: call `stop` when the window is closed, the user logs off or the computer shuts down. Python hears none
    of these, and the motors would go on. Keep the returned object; Windows waits about 5 s for `stop`."""
    import sys
    if sys.platform != "win32":
        return None
    import ctypes

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)
    def handler(event):
        if event not in (2, 5, 6):                          # close, log off, shut down; Ctrl+C goes its usual way
            return 0
        try:
            stop()
        except Exception as exc:
            print(f"The mount may still move: switch it off. ({exc or type(exc).__name__})", flush=True)
        return 1
    ctypes.windll.kernel32.SetConsoleCtrlHandler(handler, 1)
    return handler


def serve(session: Session, version: str, port: int = PORT) -> int:
    """Run until Ctrl+C. The mount is stopped and both devices are let go on the way out."""
    import uvicorn
    if not (find_spec("websockets") or find_spec("wsproto")):
        print("The Python package 'websockets' is missing, and the page cannot work without it.")
        session.close()
        return 1
    if session.parts.simulated:
        print("SIMULATED: no real mount or camera is used.")
    print(f"{version}\nOpen http://localhost:{port}  (Ctrl+C ends the program and stops the mount)\n"
          "If this computer or program dies while the mount moves, switch the mount off.", flush=True)
    kept = stop_when_closed(lambda: session.stop("The program is closing.").result(4))  # noqa: F841 (Windows calls it)

    class Server(uvicorn.Server):
        def handle_exit(self, sig, frame):
            session.stop("The program is closing.")         # before anything else is shut down
            super().handle_exit(sig, frame)
    try:
        Server(uvicorn.Config(create_app(session, version, port), host=HOST, port=port, log_level="warning",
                              ws_max_size=4096, timeout_graceful_shutdown=2)).run()
    except KeyboardInterrupt:
        pass
    finally:
        session.close()
    return 0
