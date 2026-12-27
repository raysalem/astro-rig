import time
from pathlib import Path

import pytest
from fake_ports import make_session, wait_until
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from astro_rig.web import server
from astro_rig.web.server import create_app

HERE = "http://127.0.0.1:8765"


@pytest.fixture
def rig(tmp_path):
    session = make_session(tmp_path)
    app = create_app(session, "astro-rig-test")
    with TestClient(app, base_url=HERE) as client:
        client.token = app.state.token
        client.session = session
        yield client


def post(rig, path, body=None, **headers):
    return rig.post(path, json=body, headers={"X-Astro-Token": rig.token, **headers})


def socket(rig, origin=HERE, token=None, host="127.0.0.1:8765"):
    headers = {"host": host}
    if origin:
        headers["origin"] = origin
    return rig.websocket_connect("/ws", subprotocols=["astro-rig", f"token.{token or rig.token}"], headers=headers)


def status_where(ws, check, tries=60):
    for _ in range(tries):
        message = ws.receive_json()
        if message["type"] == "status" and check(message):
            return message
    raise AssertionError("no such status")


POSTS = [("/api/stop", None), ("/api/connect", {"device": "mount"}), ("/api/camera/settings", {"changes": {"iso": "auto"}}),
         ("/api/mount/confirm-level", None),
         ("/api/setups/save", {"name": "x"}), ("/api/setups/apply", {"name": "x"}), ("/api/align/start", None),
         ("/api/align/cancel", None), ("/api/align/toward", {"az_deg": 10}), ("/api/photos/start", {"count": 1}), ("/api/photos/cancel", None),
         ("/api/queue/add", {"name": "M1", "minutes": 1}), ("/api/queue/list", {"text": "M1", "minutes": 1}),
         ("/api/objects/own", {"text": ""}), *((f"/api/queue/row/{a}", {"id": 1}) for a in ("remove", "up", "down", "again")),
         *((f"/api/queue/{a}", None) for a in ("start", "skip", "stop", "clear")),
         ("/api/site", {"lat_deg": 1, "lon_deg": 2}), ("/api/time/confirm", None), ("/api/object/start", {"name": "M1"}),
         ("/api/stack/choose", {"n": 1, "use": True}),
         ("/api/mount/calibrate", None), ("/api/setup/start", None), ("/api/align/south", None), ("/api/defaults", {"camera_points": "up"}), ("/api/mount/confirm-camera", None), ("/api/follow/start", None),
         ("/api/follow/stop", None)]


@pytest.mark.parametrize("path,body", POSTS)
def test_every_action_needs_the_token(rig, path, body):
    before = list(rig.session.fm.log), rig.session.fc.now.copy(), rig.session.fc.shots
    assert rig.post(path, json=body).status_code == 403
    assert rig.post(path, json=body, headers={"X-Astro-Token": "wrong\u00e9".encode("latin-1")}).status_code == 403
    assert (rig.session.fm.log, rig.session.fc.now, rig.session.fc.shots) == before


def test_all_actions_are_in_the_token_test_and_none_is_a_get(rig):
    routes = [r for r in rig.app.routes if getattr(r, "methods", None)]
    posts = {r.path for r in routes if "POST" in r.methods}
    assert {p.replace("row/{action}", "row/up").replace("{action}", "start") for p in posts} <= {p for p, _ in POSTS}
    assert {r.path for r in routes if "GET" in r.methods} == {"/", "/api/status", "/api/live.jpg", "/api/photos/{pid}.jpg",
                                                                      "/api/objects", "/api/objects/own", "/api/sequence"}


@pytest.mark.parametrize("host", ["evil.example:8765", "127.0.0.1", "127.0.0.1:80", "localhost:8766", "0.0.0.0:8765", ""])
def test_wrong_host_is_refused_everywhere(rig, host):
    assert rig.get("/", headers={"host": host}).status_code == 403
    assert rig.get("/api/status", headers={"host": host}).status_code == 403
    assert post(rig, "/api/stop", host=host).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with socket(rig, host=host):
            pass


def test_localhost_works_with_its_own_origin(rig):
    ok = {"host": "localhost:8765", "origin": "http://localhost:8765"}
    assert post(rig, "/api/stop", **ok).status_code == 200


@pytest.mark.parametrize("origin", ["http://evil.example", "null", "https://127.0.0.1:8765", "http://127.0.0.1:5050"])
def test_wrong_origin_is_refused(rig, origin):
    assert post(rig, "/api/stop", origin=origin).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with socket(rig, origin=origin):
            pass


def test_socket_needs_origin_and_token(rig):
    for bad in ({"origin": None}, {"token": "wrong"}):
        with pytest.raises(WebSocketDisconnect):
            with socket(rig, **bad):
                pass


def test_no_cors_and_the_page_cannot_be_framed(rig):
    reply = rig.get("/", headers={"origin": "http://evil.example"})
    assert "access-control-allow-origin" not in reply.headers
    assert reply.headers["x-frame-options"] == "DENY"
    assert rig.options("/api/stop", headers={"origin": "http://evil.example"}).status_code == 403


def test_page_has_version_token_and_the_kit_tokens(rig):
    page = rig.get("/").text
    assert rig.token in page and "astro-rig-test" in page and "%" not in page.split("<body>")[1].split("</header>")[0]
    kit = Path(__file__).parent.parent.parent / "dev-notes/kit/tokens.css"   # clone of the dev-notes repository beside this repo
    if not kit.exists():
        pytest.skip("dev-notes clone not beside this repo")
    assert rig.get("/static/tokens.css").content.split() == kit.read_bytes().split()


def test_hold_over_the_socket_and_close_stops_the_mount(rig):
    m = rig.session.fm
    with socket(rig) as ws:
        ws.send_json({"type": "hold", "press": 1, "az": 1, "alt": 0, "speed": "slow"})
        status_where(ws, lambda s: s["mount"]["held"] == {"az": 1, "alt": 0})
        ws.send_json({"type": "held", "press": 1})
        wait_until(lambda: m.count("keep_alive"))
        assert m.moving
    wait_until(lambda: not m.moving, timeout=0.4)           # sooner than the 0.6 s heartbeat limit


def test_release_stops_and_silence_stops(rig):
    m = rig.session.fm
    with socket(rig) as ws:
        ws.send_json({"type": "hold", "press": 1, "az": 0, "alt": -1, "speed": "fast"})
        wait_until(lambda: m.moving)
        ws.send_json({"type": "release"})
        wait_until(lambda: not m.moving, timeout=0.4)
        ws.send_json({"type": "hold", "press": 1, "az": 0, "alt": -1, "speed": "fast"})
        wait_until(lambda: m.moving)
        status_where(ws, lambda s: "quiet" in s["stop"]["reason"])
        assert not m.moving


def test_second_page_stops_the_mount_and_takes_over(rig):
    m = rig.session.fm
    with socket(rig) as first:
        first.send_json({"type": "hold", "press": 1, "az": 1, "alt": 0, "speed": "slow"})
        wait_until(lambda: m.moving)
        with socket(rig) as second:
            wait_until(lambda: not m.moving, timeout=0.4)
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    first.receive_json()
            assert closed.value.code == server.TAKEN_OVER
            second.send_json({"type": "hold", "press": 1, "az": 1, "alt": 0, "speed": "slow"})
            wait_until(lambda: m.moving)


def test_nonsense_on_the_socket_closes_it_and_stops(rig):
    m = rig.session.fm
    with socket(rig) as ws:
        ws.send_json({"type": "hold", "press": 1, "az": 1, "alt": 0, "speed": "slow"})
        wait_until(lambda: m.moving)
        ws.send_text("{")
        wait_until(lambda: not m.moving, timeout=0.4)


def test_refused_hold_says_why(rig):
    rig.session.fm.stop_ok = False
    assert post(rig, "/api/stop").json() == {"confirmed": False}
    with socket(rig) as ws:
        ws.send_json({"type": "hold", "press": 1, "az": 1, "alt": 0, "speed": "slow"})
        while (message := ws.receive_json())["type"] != "refused":
            assert message["stop"]["unconfirmed"]
        assert "not confirmed" in message["message"]
        rig.session.fm.stop_ok = True
        assert post(rig, "/api/stop").json() == {"confirmed": True}
        status_where(ws, lambda s: not s["stop"]["unconfirmed"])


def test_live_view_only_while_a_page_wants_it(rig):
    assert rig.get("/api/live.jpg").status_code == 204
    with socket(rig) as ws:
        ws.send_json({"type": "live", "on": True})
        wait_until(lambda: rig.get("/api/live.jpg").status_code == 200)
        reply = rig.get("/api/live.jpg")
        assert reply.headers["content-type"] == "image/jpeg" and int(reply.headers["x-frame"]) > 0
    time.sleep(0.1)
    before = rig.session.fc.log.count("live")
    time.sleep(0.15)
    assert rig.session.fc.log.count("live") == before


def test_settings_setups_and_a_photo(rig):
    assert post(rig, "/api/camera/settings", {"changes": {"iso": "auto"}}).json()["settings"]["iso"] == "auto"
    bad = post(rig, "/api/camera/settings", {"changes": {"colour": "x"}})
    assert bad.status_code == 409 and "colour" in bad.json()["error"]
    assert post(rig, "/api/setups/save", {"name": "Moon"}).json() == {"name": "Moon"}
    assert post(rig, "/api/setups/save", {"name": "Moon"}).json()["exists"] is True
    assert post(rig, "/api/setups/save", {"name": "Moon", "replace": True}).status_code == 200
    assert post(rig, "/api/photos/start", {"count": 1}).status_code == 202
    wait_until(lambda: rig.session.sequence.state == "done")
    photo = rig.get("/api/status").json()["sequence"]["photos"][0]
    assert rig.get(f"/api/photos/{photo['id']}.jpg").headers["content-type"] == "image/jpeg"
    assert rig.get("/api/photos/999.jpg").status_code == 404
    assert post(rig, "/api/align/start").json()["error"] == "Star solving is not in this build yet."


def test_server_stop_closes_the_devices(tmp_path):
    session = make_session(tmp_path)
    with TestClient(create_app(session, "v"), base_url=HERE):
        pass
    assert session.fm.log[-2:] == ["stop", "close"] and session.fc.log[-1] == "close"


def test_level_question_over_http_and_speed_starts_slow(tmp_path):
    session = make_session(tmp_path, level=False)
    app = create_app(session, "v")
    with TestClient(app, base_url=HERE) as client:
        assert client.get("/api/status").json()["mount"]["level_ok"] is False
        assert client.post("/api/mount/confirm-level", headers={"X-Astro-Token": app.state.token}).status_code == 200
        assert client.get("/api/status").json()["mount"]["level_ok"] is True
        assert 'value="slow" checked' in client.get("/").text


@pytest.mark.parametrize("move,closes", [({"az": 0, "alt": 0}, False), ({"az": True, "alt": 0}, False),
                                         ({"az": 1, "alt": 5}, False), ({"axis": "az", "direction": 1}, True)])
def test_wrong_moves_on_the_socket_do_not_move(rig, move, closes):
    with socket(rig) as ws:
        ws.send_json({"type": "hold", "press": 1, "speed": "slow", **move})
        if closes:
            with pytest.raises(WebSocketDisconnect):
                while True:
                    ws.receive_json()
        else:
            while ws.receive_json()["type"] != "refused":
                pass
    assert not rig.session.fm.count("jog")


def test_only_the_closed_connection_noise_is_left_out():
    class Loop:
        seen = []
        default_exception_handler = seen.append

    class Handle:
        def __init__(self, name):
            self.name = name

        def __repr__(self):
            return f"<Handle {self.name}(None)>"
    lost, other = Handle("_ProactorBasePipeTransport._call_connection_lost"), Handle("push")
    server._loop_problem(Loop, {"exception": ConnectionResetError(), "handle": lost})
    assert Loop.seen == []
    rest = [{"exception": ConnectionResetError(), "handle": other}, {"exception": ValueError(), "handle": lost},
            {"message": "no exception"}]
    for context in rest:
        server._loop_problem(Loop, context)
    assert Loop.seen == rest
