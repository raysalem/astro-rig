"""The page's own JavaScript in a real browser: everything that must let go of an arrow does."""
import dataclasses
import json
import socket
import threading
import time

import pytest
from browser import Page, find_browser
from fake_ports import FakeStack, jpeg, make_session, solved, wait_until

from astro_rig.session.calibration import Check
from astro_rig.session.place import Place, Site
from astro_rig.session.runs import _Dust, _Point
from astro_rig.session.worker import SessionError

pytest.importorskip("websockets")
uvicorn = pytest.importorskip("uvicorn")
pytestmark = pytest.mark.skipif(find_browser() is None, reason="needs Chrome or Edge")

UP = "[data-arrow=ArrowUp]"


def label(point):
    if point.shot.name == "no names":
        raise SessionError("The list of names is missing.")
    return jpeg((80, 40))


def new_stack(solve):
    stack = FakeStack(bad={2}, unusable={5})
    stack.solve = solve
    return stack


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    from astro_rig.web.server import create_app
    tmp = tmp_path_factory.mktemp("page")
    session = make_session(tmp, place=Place(tmp / "site.json"), sun_alt=lambda site, when: 30.0,
                           solve=lambda photo, shot, cancel, limit_s: solved(), new_stack=new_stack, label=label)
    with socket.socket() as s:                   # any free port, never the usual one
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(session, "test", port), host="127.0.0.1", port=port,
                                           log_level="warning", timeout_graceful_shutdown=1))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    browser = None
    try:
        wait_until(lambda: server.started, 10)
        browser = Page(find_browser(), tmp / "profile", f"http://127.0.0.1:{port}/")
        browser.session = session
        wait_until(lambda: "ready" in (browser.js("document.querySelector('#mount-line')?.textContent") or ""), 15)
        yield browser
        assert not browser.errors, [e.get("exception", e).get("description") for e in browser.errors]
    finally:
        if browser:
            browser.close()
        server.should_exit = True
        thread.join(10)
        session.close()


def press_arrow(page):
    """Wait until the arrow can be used and stands still (the panel fills in after loading), then press it."""
    page.js("openTab('mount')")
    seen = [None]

    def still():
        was, seen[0] = seen[0], page.js(f"(() => {{ const b = document.querySelector('{UP}'); return b.disabled ? null"
                                        " : JSON.stringify(b.getBoundingClientRect()); })()")
        time.sleep(0.15)
        return seen[0] and seen[0] == was
    wait_until(still, 10)
    page.mouse("mouseMoved", UP)
    page.mouse("mousePressed", UP)


ENDS = {
    "button up": lambda p: p.mouse("mouseReleased", UP),
    "window loses focus": lambda p: p.js("dispatchEvent(new Event('blur'))"),
    # the browser reports a lost pointer with the next pointer event
    "pointer lost": lambda p: (p.js(f"document.querySelector('{UP}').releasePointerCapture(pointer)"),
                               p.mouse("mouseMoved", "#mount-line")),
    "pointer cancelled": lambda p: p.js(f"document.querySelector('{UP}').dispatchEvent("
                                        "new PointerEvent('pointercancel', { pointerId: pointer }))"),
    "Esc": lambda p: p.key("Escape", 27),
    "tab hidden": lambda p: p.js("Object.defineProperty(document, 'hidden', { value: true, configurable: true });"
                                 "document.dispatchEvent(new Event('visibilitychange')); delete document.hidden"),
}


@pytest.mark.parametrize("end", ENDS)
def test_everything_that_must_end_a_hold_does(page, end):
    m = page.session.fm
    page.js(f"document.querySelector('{UP}').addEventListener('pointerdown', e => {{ window.pointer = e.pointerId; }})")
    press_arrow(page)
    try:
        wait_until(lambda: m.moving)
        time.sleep(0.9)                          # longer than the heartbeat limit: the page is keeping it alive
        assert m.moving
        ENDS[end](page)
        wait_until(lambda: not m.moving, timeout=0.5)
        time.sleep(0.4)
        assert not m.moving and page.session.snapshot()["mount"]["held"] is None
        assert "quiet" not in page.session.snapshot()["stop"]["reason"]          # the event did it, not the watchdog
    finally:
        if end != "button up":
            page.mouse("mouseReleased", UP)


def test_arrow_key_moves_while_the_pad_has_focus_and_stops_when_it_loses_it(page):
    m = page.session.fm
    wait_until(lambda: page.js(f"document.querySelector('{UP}').disabled") is False)
    page.js("document.querySelector('#pad').focus()")
    page.key("ArrowUp", 38)
    wait_until(lambda: m.moving)
    page.js("document.querySelector('#night').focus()")
    wait_until(lambda: not m.moving, timeout=0.5)
    page.key("ArrowUp", 38, "keyUp")


KEYS = {"ArrowLeft": 37, "ArrowUp": 38, "ArrowRight": 39, "ArrowDown": 40}


@pytest.fixture
def pad(page):
    """The pad with the focus, nothing pressed and an empty log. `pad.moves()` are the moves asked for."""
    m = page.session.fm
    wait_until(lambda: not m.moving and page.js(f"document.querySelector('{UP}')?.disabled") is False, 10)
    page.js("document.activeElement.blur(); document.querySelector('#pad').focus()")
    m.log.clear()
    page.moves = lambda: [x[1:3] for x in list(m.log) if x[0] == "jog"]
    page.down = lambda *names: [page.key(n, KEYS[n]) for n in names]
    page.up = lambda *names: [page.key(n, KEYS[n], "keyUp") for n in names]
    yield page
    m.stop_gate.set()
    page.up(*KEYS)
    wait_until(lambda: not m.moving)


@pytest.mark.parametrize("name,label,move", [("UpLeft", "Up and left", (-1, 1)), ("UpRight", "Up and right", (1, 1)),
                                             ("DownLeft", "Down and left", (-1, -1)),
                                             ("DownRight", "Down and right", (1, -1))])
def test_diagonal_buttons_move_both_motors_and_stop_on_release(pad, name, label, move):
    m, sign = pad.session.fm, pad.js("AZ_RIGHT")
    button = f"[data-arrow={name}]"
    assert pad.js(f"document.querySelector('{button}').ariaLabel") == label
    pad.mouse("mouseMoved", button)
    pad.mouse("mousePressed", button)
    try:
        wait_until(lambda: m.moving)
        assert pad.moves() == [(move[0] * sign, move[1])]
        time.sleep(0.9)
        assert m.moving
    finally:
        pad.mouse("mouseReleased", button)
    wait_until(lambda: not m.moving, timeout=0.5)


@pytest.mark.parametrize("keys,move", [(("ArrowUp", "ArrowRight"), (1, 1)), (("ArrowLeft", "ArrowUp"), (-1, 1)),
                                       (("ArrowDown", "ArrowLeft"), (-1, -1)), (("ArrowRight", "ArrowDown"), (1, -1))])
def test_two_keys_move_diagonally_and_letting_go_of_one_goes_on_with_the_other(pad, keys, move):
    m, sign = pad.session.fm, pad.js("AZ_RIGHT")
    diagonal = (move[0] * sign, move[1])
    pad.down(*keys)
    wait_until(lambda: m.moving and pad.moves()[-1:] == [diagonal])
    time.sleep(0.9)
    assert m.moving and pad.moves()[-1] == diagonal
    pad.up(keys[0])
    wait_until(lambda: m.moving and pad.moves()[-1] != diagonal)
    assert pad.moves()[-1] == ((0, move[1]) if keys[0] in ("ArrowLeft", "ArrowRight") else (diagonal[0], 0))
    pad.up(keys[1])
    wait_until(lambda: not m.moving, timeout=0.5)


def send_key(page, kind, key, code):
    page.js(f"document.querySelector('#pad').dispatchEvent(new KeyboardEvent('{kind}', "
            f"{{ key: '{key}', code: '{code}', bubbles: true, cancelable: true }}))")


def test_a_key_is_let_go_by_its_place_on_the_keyboard_and_the_keypad_moves_nothing(pad):
    m = pad.session.fm
    send_key(pad, "keydown", "ArrowUp", "Numpad8")
    time.sleep(0.3)
    assert pad.moves() == [] and not m.moving
    send_key(pad, "keyup", "8", "Numpad8")       # Num Lock pressed meanwhile
    send_key(pad, "keydown", "ArrowUp", "ArrowUp")
    wait_until(lambda: m.moving)
    send_key(pad, "keyup", "Other", "ArrowUp")
    wait_until(lambda: not m.moving, timeout=0.5)


def test_keys_let_go_while_the_direction_changes_do_not_move_again(pad):
    m = pad.session.fm
    pad.down("ArrowUp")
    wait_until(lambda: m.moving)
    m.stop_gate.clear()                          # the stop takes a while, as on the real mount
    pad.down("ArrowRight")
    time.sleep(0.2)
    pad.up("ArrowUp", "ArrowRight")
    time.sleep(0.2)
    m.stop_gate.set()
    time.sleep(0.4)
    assert pad.moves() == [(0, 1)] and not m.moving and pad.session.snapshot()["mount"]["held"] is None


def test_a_late_status_about_the_last_move_does_not_end_the_new_one(pad):
    m = pad.session.fm
    pad.down("ArrowUp", "ArrowRight")
    wait_until(lambda: m.moving and pad.moves()[-1:] == [(pad.js("AZ_RIGHT"), 1)])
    assert pad.js("""(() => { const now = status; hold.seen = false;
        for (const held of [{ az: 0, alt: 1 }, null]) { status = { ...now, mount: { ...now.mount, held } }; endLostHold(); }
        status = now; return hold !== null; })()""")


def test_opposite_keys_do_not_move(pad):
    m = pad.session.fm
    pad.down("ArrowLeft", "ArrowRight")
    time.sleep(0.3)                              # the first key alone moves it for a moment
    wait_until(lambda: not m.moving)
    count = len(pad.moves())
    pad.down("ArrowUp")
    time.sleep(0.3)
    assert len(pad.moves()) == count and not m.moving


@pytest.mark.parametrize("end", ["window loses focus", "Esc", "tab hidden"])
def test_what_ends_a_hold_also_forgets_both_keys(pad, end):
    m = pad.session.fm
    pad.down("ArrowUp", "ArrowRight")
    wait_until(lambda: m.moving and len(pad.moves()) == 2 or pad.moves() == [(pad.js("AZ_RIGHT"), 1)])
    ENDS[end](pad)
    wait_until(lambda: not m.moving, timeout=0.5)
    count = len(pad.moves())
    pad.up("ArrowUp")                            # the other key is still down: that alone must not start anything
    time.sleep(0.3)
    assert len(pad.moves()) == count and not m.moving


def test_reload_with_two_keys_down_stops_and_stays_stopped(pad):
    m = pad.session.fm
    pad.down("ArrowUp", "ArrowRight")
    wait_until(lambda: m.moving)
    pad.command("Page.enable")
    pad.command("Page.reload")
    wait_until(lambda: not m.moving, timeout=2)
    wait_until(lambda: "ready" in (pad.js("document.querySelector('#mount-line')?.textContent") or ""), 10)
    count = len(pad.moves())
    time.sleep(0.4)
    assert len(pad.moves()) == count and not m.moving


def test_site_form_and_time_lead_to_the_sun_warning(page):
    def text(name):
        return page.js(f"document.querySelector('#{name}').textContent")
    assert "not entered" in text("site-text") and "Enter the site" in text("sun")
    page.js("""document.querySelector('#site-change').click();
        document.querySelector('#site-lat').value = '-12.5'; document.querySelector('#site-lon').value = '30.25';
        document.querySelector('#site-form').requestSubmit()""")
    wait_until(lambda: "[-12.50, 30.25]" in text("site-text"))
    assert page.session.place.site == Site(-12.5, 30.25, 0)
    page.js("document.querySelector('#time-ok').click()")
    wait_until(lambda: text("sun").startswith("The Sun is up"))
    assert page.js("document.querySelector('#sun').className") == "warning"


def test_the_side_bar_folds_and_the_status_stays(page):
    def shown():
        return page.js("!document.querySelector('#body-devices').hidden")

    def width(name):
        return page.js(f"document.querySelector('{name}').getBoundingClientRect().width")
    assert shown() and page.js("innerWidth") > 1000
    wide = width(".work")
    page.js("document.querySelector('#fold-devices').click()")
    assert not shown() and width("#side-devices") < 60 and width(".work") > wide + 200
    assert page.js("localStorage.getItem('side-devices')") == "0"
    for name in ("mount-line", "camera-line", "align-line", "follow-line", "photo-line", "az", "alt", "stop", "now-line"):
        assert page.js(f"document.querySelector('#{name}').checkVisibility() && document.querySelector('#{name}').textContent.length > 0"), name
    page.js("document.querySelector('#object-search').dispatchEvent(new KeyboardEvent('keydown', { key: 'm', bubbles: true }))")
    assert not shown()                               # typing a name folds nothing
    page.js("document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'm', bubbles: true }))")
    assert shown() and width("#side-devices") > 200


def test_three_parts_that_never_cover_each_other(page):
    box = """(n => { const r = document.querySelector(n).getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom].map(Math.round); })"""
    at = lambda name: page.js(f"{box}('{name}')")
    fits = "document.documentElement.scrollHeight <= innerHeight && document.documentElement.scrollWidth <= innerWidth"
    try:
        for tab in ("setup", "mount", "camera", "object", "queue"):
            page.js(f"openTab('{tab}')")
            head, side, photo, targets = at("header"), at("#side-devices"), at("main"), at("#side-targets")
            assert head[3] <= side[1] and side[2] <= photo[0] and photo[2] <= targets[0] and page.js(fits), (tab, head, side, photo, targets)
            assert page.js("[...document.querySelectorAll('.panel')].filter(p => !p.hidden).length") == 2
        page.js("document.querySelector('#fold-targets').click(); document.querySelector('#fold-devices').click()")
        full = at("main")
        assert full[2] - full[0] > page.js("innerWidth") - 60 and at("header")[3] <= full[1] and at("#stop")[2] > 0 and page.js(fits)
        assert page.js("document.querySelector('#stop').checkVisibility() && document.querySelector('#mount-line').checkVisibility()")
    finally:
        page.js("setSide('devices', true); setSide('targets', true); openTab('setup'); openTab('object')")


def test_the_page_opens_a_tab_by_itself_but_never_takes_one_away(page):
    shown = lambda name: page.js(f"!document.querySelector('#panel-{name}').hidden")
    page.js("openTab('object'); openTab('camera'); offerTab('queue')")
    assert shown("queue") and not shown("object") and shown("camera")
    page.js("openTab('object'); document.querySelector('#object-search').focus(); offerTab('queue')")
    assert shown("object")
    page.js("document.activeElement.blur(); openTab('setup')")


def test_changing_the_tab_lets_go_of_the_arrow(page):
    m = page.session.fm
    press_arrow(page)
    try:
        wait_until(lambda: m.moving)
        page.js("document.querySelector('#tab-camera').click()")
        wait_until(lambda: not m.moving, timeout=0.5)
        assert not page.js("padHasKeys()")
    finally:
        page.js("openTab('mount')")
        page.mouse("mouseReleased", UP)
        page.js("openTab('setup')")


def test_stop_stays_on_the_screen_of_a_phone(page):
    page.command("Emulation.setDeviceMetricsOverride", width=420, height=800, deviceScaleFactor=1, mobile=False)
    try:
        page.js("scrollTo(0, document.documentElement.scrollHeight)")
        top, bottom = page.js("(r => [r.top, r.bottom])(document.querySelector('#stop').getBoundingClientRect())")
        assert page.js("scrollY") > 500 and top >= 0 and bottom <= 800
        assert page.js("document.documentElement.scrollWidth <= innerWidth")
    finally:
        page.command("Emulation.clearDeviceMetricsOverride")
        page.js("scrollTo(0, 0)")


def test_the_object_list_has_a_filter_for_each_column(page):
    page.js("""window.keepList = listObjects; objects = [
      { name: "M45", common: "Pleiades", kind: "open cluster", magnitude: 1.2, alt_deg: 62, rising: true, why: "" },
      { name: "M13", common: "", kind: "globular cluster", magnitude: 5.8, alt_deg: 33, rising: false, why: "" },
      { name: "M42", common: "Orion Nebula", kind: "nebula", magnitude: 4.0, alt_deg: 50, rising: false, why: "" },
      { name: "M57", common: "", kind: "planetary nebula", magnitude: null, alt_deg: 41, rising: true, why: "Too near the Sun." }];
      asked++; openTab("object"); asked++; render()""")
    seen = lambda: page.js("[...document.querySelectorAll('#objects label')].map(l => l.querySelector('span').textContent)")
    only = lambda which, v: page.js(f"(() => {{ const s = document.querySelector('#only-{which}'); s.value = {v!r}; s.onchange(); }})()")
    try:
        cells = page.js("[...document.querySelectorAll('#objects label')][0].innerText.split('\\n').map(x => x.trim()).filter(Boolean)")
        assert cells == ["M45, Pleiades", "open cluster", "1.2", "62°", "rising"], cells
        for which, value, names in (("kind", "cluster", ["M45, Pleiades", "M13"]), ("kind", "open cluster", ["M45, Pleiades"]), ("kind", "nebula", ["M42, Orion Nebula", "M57"]),
                                    ("bright", "4", ["M45, Pleiades", "M42, Orion Nebula"]), ("high", "45", ["M45, Pleiades", "M42, Orion Nebula"]), ("way", "sinking", ["M13", "M42, Orion Nebula"])):
            only(which, value)
            assert seen() == names, (which, value, seen())
            only(which, "")
        page.js("chosen = 'M42'; render()")
        only("way", "rising")
        assert page.js("chosen") == "" and "2 of 4" in page.js("document.querySelector('#object-title').textContent")
    finally:
        for which in ("kind", "bright", "high", "way"):
            only(which, "")
        page.js("objects = []; render()")


def test_on_a_phone_both_warnings_are_seen(page):
    page.command("Emulation.setDeviceMetricsOverride", width=390, height=800, deviceScaleFactor=1, mobile=False)
    try:
        top, a_low, b_high, low, clear = page.js("""(() => { const a = document.getElementById("stop-bar"), b = document.getElementById("link-bar"), was = [a.hidden, b.hidden];
          a.hidden = b.hidden = false; scrollTo(0, 600); const x = a.getBoundingClientRect(), y = b.getBoundingClientRect(), c = getComputedStyle(b).backgroundColor;
          [a.hidden, b.hidden] = was; scrollTo(0, 0); return [x.top, x.bottom, y.top, y.bottom, c]; })()""")
        assert top > 400 and a_low <= b_high + 1 and low <= 801 and clear not in ("transparent", "rgba(0, 0, 0, 0)")
    finally:
        page.command("Emulation.clearDeviceMetricsOverride")


def test_everything_to_set_up_is_in_one_area_and_the_side_can_be_chosen(page):
    s = page.session
    inside = page.js("[...document.querySelector('#panel-setup').querySelectorAll('button')].map(b => b.id)")
    assert {"mount-connect", "level-ok", "calibrate", "camera-connect", "camera-on", "align-start", "toward-set"} <= set(inside)

    def text(name):
        return page.js(f"document.querySelector('#{name}').textContent")
    try:
        assert "all around" in text("toward-text") and "Expected error with 4 photos: about 0.07" in text("align-advice")
        page.js("document.querySelector('#toward-set').click()")
        wait_until(lambda: s.defaults.toward is not None and "at most 60" in text("toward-text"))
        assert "about 0.10" in text("align-advice") and "Recommended" not in text("align-advice")
        page.js("(e => { e.value = 200; e.dispatchEvent(new Event('change')); })(document.querySelector('#toward-az'))")
        wait_until(lambda: s.defaults.toward == 200 and "Az 200" in text("toward-text"))
        page.js("document.querySelector('#toward-clear').click()")
        wait_until(lambda: s.defaults.toward is None and "all around" in text("toward-text"))
        s.defaults.remember_stood({"lean_deg": 2.4, "lean_az": 243.0, "camera_deg": -8.0})
        wait_until(lambda: "raise the tripod a little on its south-west side" in text("stood-text") and "tilt the camera 8\u00b0 up" in text("stood-text"))
    finally:
        s.defaults.toward = None


def test_the_alignment_settings_are_kept_and_shown_on_one_line(page):
    s = page.session

    def line():
        return page.js("document.querySelector('#align-settings').textContent")

    def choose(name, value):
        page.js(f"(() => {{ const e = document.querySelector('#{name}'); e.value = '{value}'; e.dispatchEvent(new Event('change')); }})()")
    try:
        wait_until(lambda: "automatic" in line())
        choose("align-low", 60)
        wait_until(lambda: "lowest at 60\u00b0" in line() and "automatic" not in line())
        choose("default-photos", 3)
        wait_until(lambda: line().startswith("Your settings: no wedge, camera forward when level, 3 photos"))
        assert s.defaults.values["lowest_deg"] == 60 and s.defaults.photos == 3
        choose("align-low", 10)
        wait_until(lambda: "30 to 65" in page.js("document.querySelector('#default-why').textContent"))
        choose("align-low", "")
        wait_until(lambda: "automatic" in line())
    finally:
        s.save_defaults({"photos": 5, "lowest_deg": None})


def test_hiding_the_mount_lets_go_of_the_arrow(page):
    m = page.session.fm
    press_arrow(page)
    try:
        wait_until(lambda: m.moving)
        page.js("document.querySelector('#fold-devices').click()")
        wait_until(lambda: not m.moving, timeout=0.5)
    finally:
        page.mouse("mouseReleased", UP) if page.js("!document.querySelector('#body-devices').hidden") else None
        page.js("if (document.querySelector('#body-devices').hidden) document.querySelector('#fold-devices').click()")


def test_stack_and_single_photos(page):
    s = page.session

    def text(name):
        return page.js(f"document.querySelector('#{name}').textContent")

    def src():
        return page.js("document.querySelector('#view').getAttribute('src')")

    def click(name):
        page.js(f"document.querySelector('#{name}').click()")
    click("tab-camera")
    wait_until(lambda: not page.js("document.querySelector('#photo-start').disabled"), 10)     # the page may be new
    page.js("document.querySelector('#photo-count').value = 60")
    click("photo-start")
    wait_until(lambda: s.stacking.view()["state"] == "done", 20)
    wait_until(lambda: "58 of 60 photos used" in text("stack-text"))
    stack = s.stacking.view()
    wait_until(lambda: src() == f"/api/photos/{stack['labelled']}.jpg", 10)         # the final stack, with names
    assert text("view-caption") == "Stack of 58 photos"
    wait_until(lambda: page.js("document.querySelectorAll('#photos li').length") == 60)       # more than the status has
    photos = s.sequence.listing()["photos"]

    click("names")
    wait_until(lambda: src() == f"/api/photos/{stack['photo']}.jpg")
    assert page.js("localStorage.getItem('names')") == "0" and text("names") == "Show names"
    page.key("n", 78)                                                               # stack, photo 1, photo 2
    page.key("n", 78, "keyUp")
    click("view-next")
    wait_until(lambda: src() == f"/api/photos/{photos[1]['id']}.jpg")
    assert "left out: Clouds." in text("view-caption") and text("view-use") == "Use photo"
    click("names")
    wait_until(lambda: src() == f"/api/photos/{photos[1]['labelled']}.jpg")
    click("view-use")
    wait_until(lambda: "59 of 60 photos used" in text("stack-text"))
    wait_until(lambda: text("view-use") == "Leave out")
    assert page.js("document.querySelector('#photos').children[1].textContent").endswith("used")

    s.sequence.items[2].shot.name = "no names"
    page.js("document.querySelector('#photos').children[2].querySelector('button').click()")
    wait_until(lambda: "names is missing" in text("view-why"))
    assert src() == f"/api/photos/{photos[2]['id']}.jpg"
    page.js("document.querySelector('#photos').children[4].querySelector('button').click()")
    assert page.js("document.querySelector('#view-use').disabled")
    assert page.js("document.querySelector('#view-use').title") == "This photo cannot be used: Clouds."
    assert page.js("document.documentElement.scrollWidth <= innerWidth")
    click("back-live")
    assert page.js("document.querySelector('#names').hidden && document.querySelector('#view-next').hidden")
    page.errors[:] = [e for e in page.errors if "409" not in str(e)]


def test_the_page_says_what_is_raw(page):
    s = page.session

    def text(name):
        return page.js(f"document.querySelector('{name}').textContent")
    wait_until(lambda: page.js("document.querySelector('[data-key=format]').disabled") is False, 10)
    assert page.js("[...document.querySelector('[data-key=format]').options].map(o => o.textContent)") == [
        "RAW only (no photos from here)", "RAW + JPEG (needed to stack from RAW)", "JPEG"]
    assert page.js("[...document.querySelector('[data-key=quality]').options].map(o => o.textContent)") == [
        "Extra fine", "Fine", "Standard"]
    choose = "(v => {{ const e = document.querySelector('[data-key=format]'); e.value = v; e.onchange(); }})('{}')"
    page.js("document.querySelector('#tab-camera').click()")
    page.js(choose.format("raw"))
    wait_until(lambda: "RAW only" in text("#photo-why"))
    assert page.js("document.querySelector('#photo-start').disabled")
    page.js(choose.format("raw+jpeg"))
    wait_until(lambda: page.js("document.querySelector('#photo-start').disabled") is False)
    page.js("document.querySelector('#photo-count').value = 3")
    page.js("document.querySelector('#photo-start').click()")
    wait_until(lambda: "Stack from RAW finished: 2 of 3 photos used." in text("#stack-text"), 20)
    wait_until(lambda: ".JPG + RAW: used" in text("#photos li"))
    assert page.js("document.documentElement.scrollWidth <= innerWidth")
    page.js("document.querySelector('#back-live').click()")
    s.change_settings({"format": "jpeg"}).result(2)


def test_the_arrow_keys_belong_to_the_part_that_was_clicked_last(page):
    page.js("openTab('mount')")
    s, m = page.session, page.session.fm
    s.start_photos(None, 3)
    wait_until(lambda: s.sequence.state == "done", 15)
    ids = [p["id"] for p in s.snapshot()["sequence"]["photos"]]
    wait_until(lambda: json.loads(page.js("JSON.stringify(taken().map(p => p.id))")) == ids)

    def press(key, code):
        page.js("(e => e.blur())(document.activeElement)") if key == "blur" else page.key(key, code)

    def shown():
        return page.js("shownPhoto()")

    def framed(name):
        return page.js(f"document.querySelector('#{name}').classList.contains('keys')")
    try:
        press("blur", 0)
        page.js(f"look({ids[1]})")
        wait_until(lambda: framed("viewer") and not framed("pad"))
        moves = m.count("jog") if hasattr(m, "count") else 0
        page.key("ArrowRight", 39)
        assert shown() == ids[2]
        page.key("ArrowLeft", 37)
        page.key("ArrowLeft", 37)
        assert shown() == ids[0] and not m.moving and (not moves or m.count("jog") == moves)
        page.js("document.querySelector('#pad').focus()")
        wait_until(lambda: framed("pad") and not framed("viewer"))
        page.js("document.querySelector('#pad').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', code: 'ArrowRight', bubbles: true, cancelable: true }))")
        wait_until(lambda: m.moving)
        assert shown() == ids[0]                         # the mount moved, the picture did not
        page.js("document.querySelector('#viewer').dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))")
        wait_until(lambda: not m.moving, timeout=0.5)
        page.js("document.querySelector('#viewer').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', repeat: true, bubbles: true }))")
        assert shown() == ids[0] and framed("viewer")    # the key that is still down does nothing here
        page.js("document.querySelector('#object-search').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))")
        assert shown() == ids[0]
    finally:
        page.js("(release(), look(null))")


def test_a_picture_that_no_longer_exists_makes_way_for_live_view(page):
    align = page.session.alignment
    align.points = [_Point(1, 0.0, 40.0, state="solved", photo=page.session.photos.add(jpeg()))]
    wait_until(lambda: page.js("document.querySelectorAll('#points button').length") == 1)
    page.js("document.querySelector('#points button').click()")
    assert page.js("document.querySelector('#view-caption').textContent") == "Alignment photo, point 1"
    align._drop()
    wait_until(lambda: page.js("pinned") is None)
    assert "/api/photos/" not in (page.js("document.querySelector('#view').getAttribute('src')") or "")


def test_the_dust_line_and_its_picture(page):
    align = page.session.alignment

    def text():
        return page.js("document.querySelector('#align-dust').textContent")
    page.js("document.querySelector('#tab-object').click()")
    align.points = [_Point(1, 0.0, 40.0, state="solved", photo=page.session.photos.add(jpeg()))]
    align._dust = _Dust()
    wait_until(lambda: text() == "Checking for dust\u2026")
    align._dust = _Dust("done", "Dust check: 1 dark spot.", page.session.photos.add(jpeg((90, 60))))
    wait_until(lambda: text() == "Dust check: 1 dark spot.")
    page.js("document.querySelectorAll('#points button')[1].click()")
    assert page.js("document.querySelector('#view').getAttribute('src')") == f"/api/photos/{align._dust.photo}.jpg"
    assert page.js("document.querySelector('#view-caption').textContent").startswith("Dust check on an alignment photo")
    assert page.js("document.querySelector('#names').hidden && !document.querySelector('#view-previous').disabled")
    align._drop()
    wait_until(lambda: page.js("pinned") is None and text() == "")


def test_the_queue_is_listed_reordered_and_shortened_on_the_page(page):
    q = page.session.queue
    for name, minutes in (("Vega", 10), ("Deneb", 3), ("M44", 60)):
        q.add(name, minutes, "2" if name == "Vega" else None)
    what = lambda: page.js("[...document.querySelectorAll('#queue .what')].map(e => e.textContent)")
    press = lambda row, do: page.js(f"document.querySelectorAll('#queue li')[{row}].querySelector('[data-do={do}]').click()")
    page.js("document.querySelector('#tab-queue').click()")
    assert page.js("[59.4, 59.7, 119.7, 0.3, 73].map(minutes)") == ["59.4 min", "1 h", "2 h", "0.3 min", "1 h 13 min"]
    wait_until(lambda: what() == ["Vega \u00b7 10 min", "Deneb \u00b7 3 min", "M44 \u00b7 1 h"])
    assert page.js("document.querySelector('#tab-queue').textContent") == "Queue (3)"
    assert page.js("document.querySelector('#queue-text').textContent") == "1 h 13 min of photos to go."
    assert page.js("document.querySelector('#queue-start').disabled")
    assert page.js("document.querySelectorAll('#queue [data-do=up]')[0].disabled")
    assert page.js("document.querySelectorAll('#queue [data-do=down]')[2].disabled")
    press(2, "up")
    wait_until(lambda: [w.split()[0] for w in what()] == ["Vega", "M44", "Deneb"])
    press(0, "remove")
    wait_until(lambda: [w.split()[0] for w in what()] == ["M44", "Deneb"])
    q.targets[0].state, q.targets[0].reason = "failed", "Too low now."
    wait_until(lambda: page.js("document.querySelector('#queue .how').textContent").endswith("not done \u00b7 Too low now."))
    page.js("document.querySelector('#queue-clear').click()")
    wait_until(lambda: [w.split()[0] for w in what()] == ["Deneb"])
    press(0, "remove")
    wait_until(lambda: not what() and page.js("document.querySelector('#tab-queue').textContent") == "Queue")
    page.js("document.querySelector('#tab-object').click()")


def test_a_list_and_own_objects_are_pasted_on_the_page(page):
    from astro_rig.session.compose import SIM_SITE, SIM_START
    from astro_rig.session.sky import Sky
    s = page.session
    parts, s.parts = s.parts, dataclasses.replace(s.parts, objects=Sky(Place(site=SIM_SITE, clock=lambda: SIM_START)))
    text = lambda name: page.js(f"document.querySelector('#{name}').textContent")
    hidden = lambda name: page.js(f"document.querySelector('#{name}').hidden")
    click = lambda name: page.js(f"document.querySelector('#{name}').click()")
    put = lambda name, value: page.js(f"document.querySelector('#{name}').value = {json.dumps(value)}")
    try:
        click("tab-queue")
        wait_until(lambda: page.js("!document.querySelector('#own-open').disabled"))
        click("own-open")
        wait_until(lambda: not hidden("own-form") and hidden("own-open"))
        put("own-text", "My comet, 11h 22m")
        click("own-save")
        wait_until(lambda: text("own-why").startswith("Line 1: write"))
        put("own-text", "My comet, 11h 22m, +13:11")
        click("own-save")
        wait_until(lambda: text("own-why") == "1 object saved. Search for it by name.")
        assert hidden("own-form")
        click("own-open")
        wait_until(lambda: page.js("document.querySelector('#own-text').value") == "My comet, 11h 22m, +13:11")
        click("own-close")

        click("tab-queue")
        click("list-open")
        assert not hidden("list-form")
        put("list-text", "My comet 20, M999")
        click("list-add")
        wait_until(lambda: text("list-why") == "Not found: M999. Nothing was added.")
        assert page.js("document.querySelector('#list-text').value") and not s.queue.targets
        put("list-text", "My comet 20\nM45 1 h\nVega")
        click("list-add")
        wait_until(lambda: text("list-why") == "3 targets added.")
        wait_until(lambda: text("queue-text") == "1 h 30 min of photos to go.")
        assert hidden("list-form") and page.js("document.querySelector('#list-text').value") == ""
        assert [(t.name, t.minutes) for t in s.queue.targets] == [("My comet", 20), ("M45", 60), ("Vega", 10)]
    finally:
        s.parts = parts
        for t in list(s.queue.targets):
            s.queue.remove(t.id)
        click("tab-object")


GUIDE = """(changes => { const was = status, merge = (a, b) => { const out = { ...a };
      for (const k in b) out[k] = b[k] && typeof b[k] === "object" && !Array.isArray(b[k]) ? merge(a?.[k] ?? {}, b[k]) : b[k]; return out; };
    const base = { mount: { state: "ready", level_ok: true, calibrate: true, camera_on: true, moving: false, held: null },
      camera: { state: "ready", settings: { shutter: "2" } }, calibration: { state: "done", message: "", step: "", n: 8, of: 8, left_s: null },
      alignment: { state: "done", message: "", points: [], left_s: null }, centring: { state: "idle", name: "", message: "", points: [] },
      following: { state: "idle", name: "", message: "" }, sequence: { state: "idle", taken: 0, count: 0 },
      queue: { state: "idle", message: "", targets: [], waits_for_page: false }, place: { site: { lat_deg: 1, lon_deg: 1, height_m: 0 }, time_ok: true } };
    base.stop = { unconfirmed: false, running: false };
    const s = merge(merge(was, base), changes), g = guide(s);
    return [g.step, doing(s), g.text, g.time, g.go?.id ?? "", g.other?.id ?? ""]; })"""


def targets(*rows):
    return [{"id": i, "name": n, "minutes": 5, "shutter": None, "state": st, "reason": why, "spent_s": spent, "taken": 0}
            for i, (n, st, spent, why) in enumerate(rows, 1)]


@pytest.mark.parametrize("changes, step, mount, said, time_, go, other", [
    ({"mount": {"state": "off"}}, 1, "not connected", "Level the tube, switch the mount on", "", "mount-connect", ""),
    ({"mount": {"state": "off"}, "camera": {"state": "off"}}, 1, "not connected", "put the camera on. Then connect", "", "connect-both", ""),
    ({"mount": {"state": "lost"}, "queue": {"state": "running"}}, 1, "not answering", "If it still moves, switch it off", "", "mount-connect", ""),
    ({"mount": {"level_ok": False, "calibrate": False}}, 3, "ready, standing still", "Was the tube level", "", "level-ok", ""),
    ({"mount": {"level_ok": False}, "calibration": {"state": "idle"}}, 3, "ready, standing still", "The tube was level when the mount was switched on.",
     "takes about 3 min", "setup-start", ""),
    ({"mount": {"level_ok": False}, "calibration": {"state": "idle"}, "defaults": {"stands": "wedge"}}, 3, "ready, standing still",
     "at a right angle to the fork arm when", "takes about 1 min", "setup-start", ""),
    ({"mount": {"level_ok": False}, "calibration": {"state": "idle"}, "place": {"site": None}}, 2, "ready, standing still", "Where are you?", "", "site-change", ""),
    ({"alignment": {"state": "idle"}, "defaults": {"stands": "wedge", "south": None}}, 5, "ready, standing still", "faces due south", "", "south-set", ""),
    ({"alignment": {"state": "idle"}, "defaults": {"stands": "wedge", "south": None, "camera_points": "up"}}, 5, "ready, standing still", "has to point forward", "", "", ""),
    ({"alignment": {"state": "running", "left_s": 3, "points": [{"n": 1, "state": "solved"}]}}, 5, "aligning", "Working out the alignment. The mount stands still.",
     "nearly done", "", ""),
    ({"alignment": {"state": "idle"}, "defaults": {"stands": "wedge", "south": 12.0}}, 5, "ready, standing still", "stands on the wedge", "takes about 2 min", "align-start", ""),
    ({"calibration": {"state": "idle"}}, 3, "ready, standing still", "then moves by itself", "takes about 3 min", "setup-start", ""),
    ({"calibration": {"state": "running", "step": "Following, up", "n": 3, "left_s": 41}}, 4, "calibrating", "Measuring the mount: Following, up.",
     "Check 3 of 8, about 50 s left", "", ""),
    ({"calibration": {"state": "failed", "message": "Outside the limit: GoTo."}}, 3, "ready, standing still", "The mount did not pass. Outside the limit: GoTo.",
     "takes about 3 min", "setup-start", ""),
    ({"mount": {"camera_on": False}, "camera": {"state": "off"}}, 1, "ready, standing still", "Put the camera on", "", "camera-connect", ""),
    ({"mount": {"camera_on": False}}, 4, "ready, standing still", "Is the camera on the mount", "", "camera-on", ""),
    ({"camera": {"state": "lost"}}, 1, "ready, standing still", "The camera does not answer", "", "camera-connect", ""),
    ({"alignment": {"state": "idle"}, "place": {"site": None}}, 5, "ready, standing still", "Where are you?", "", "site-change", ""),
    ({"alignment": {"state": "idle"}, "place": {"time_ok": False}}, 5, "ready, standing still", "Is that right?", "", "time-ok", ""),
    ({"alignment": {"state": "idle"}}, 5, "ready, standing still", "Align to the stars", "takes about 2 min", "align-start", ""),
    ({"alignment": {"state": "running", "left_s": 100, "points": [{"n": 1, "state": "solved"}, {"n": 2, "state": "photo"}]}}, 5, "aligning",
     "Aligning, photo 2 of 2: taking photo.", "about 2 min left", "", ""),
    ({"alignment": {"state": "running", "left_s": 40, "points": [{"n": 1, "state": "solving"}, {"n": 2, "state": "moving"}]}}, 5, "aligning",
     "photo 2 of 2: moving", "about 40 s left", "", ""),
    ({"alignment": {"state": "running", "left_s": 40, "points": [{"n": 1, "state": "failed"}, {"n": 2, "state": "solving"}]}}, 5, "aligning",
     "Finding the stars in photo 2 of 2. The mount stands still.", "about 40 s left", "", ""),
    ({"alignment": {"state": "waiting", "points": [{"n": 1, "state": "failed", "reason": "Too few stars."}]}}, 5, "ready, standing still",
     "Point 1 of 1 was not solved: Too few stars.", "", "align-retry", "align-skip"),
    ({}, 6, "ready, standing still", "Aligned. Choose what to photograph in the List.", "", "", ""),
    ({"queue": {"targets": targets(("M1", "waiting", 0, ""), ("M2", "waiting", 0, ""))}}, 6, "ready, standing still", "Ready: 2 targets, first M1.",
     "10 min of photos", "", ""),
    ({"queue": {"state": "cancelled", "targets": targets(("M1", "waiting", 60, ""))}}, 6, "ready, standing still", "Go on with 1 target, first M1.",
     "4 min of photos", "", ""),
    ({"queue": {"state": "running", "targets": targets(("M1", "moving", 0, ""), ("M2", "waiting", 0, ""))},
      "centring": {"state": "running", "name": "M1", "points": [{"n": 2, "state": "solving"}]}}, 6, "going to M1",
     "Going to M1. The mount moves by itself. Next: M2.", "Photo 2 of at most 3: solving, then 5 min of photos", "", ""),
    ({"queue": {"state": "running", "targets": targets(("M1", "photos", 60, ""))}, "following": {"state": "running", "name": "M1"}, "mount": {"moving": True}},
     6, "following M1", "Taking photos of M1 while the mount follows it. It is the last one.", "4:00 left here, all done after ", "", ""),
    ({"queue": {"state": "running", "waits_for_page": True}}, 6, "ready, standing still", "waits for a page", "", "", ""),
    ({"queue": {"state": "done", "message": "1 done, 1 failed"}}, 6, "ready, standing still", "The queue has ended: 1 done, 1 failed.", "", "", ""),
    ({"queue": {"state": "failed", "message": "The disk is full.", "targets": targets(("M1", "waiting", 0, ""))}}, 6, "ready, standing still",
     "The queue stopped: The disk is full. Ready: 1 target", "5 min of photos", "", ""),
    ({"following": {"state": "running", "name": "M1"}, "mount": {"moving": True}}, 6, "following M1", "The mount follows M1.", "", "", ""),
    ({"centring": {"state": "running", "name": "M1"}}, 6, "going to M1", "Going to M1.", "", "", ""),
    ({"centring": {"state": "running", "name": "M1", "points": [{"n": 1, "state": "solving"}]}}, 6, "going to M1",
     "looks for known stars", "Try 1 of at most 3", "", ""),
    ({"following": {"state": "cancelled", "name": "M1", "message": "Stopped."}}, 6, "ready, standing still",
     "M1 is no longer followed: STOP", "", "", ""),
    ({"alignment": {"state": "idle"}, "defaults": {"camera_points": "up"}}, 5, "ready, standing still",
     "points straight up when the tube is level. Is that so?", "takes about 2 min", "align-start", ""),
    ({"sequence": {"state": "running", "taken": 2, "count": 5}}, 6, "ready, standing still", "Taking photos.", "2 of 5 taken", "", ""),
    ({"queue": {"state": "done", "message": "1 done"}, "mount": {"held": {"az": 1, "alt": 0}}}, 6, "moving by arrow",
     "The queue has ended: 1 done. Add more", "", "", ""),
    ({"queue": {"state": "done", "message": "1 done"}, "stop": {"unconfirmed": True}}, 6, "stop not confirmed", "The queue has ended: 1 done. Add more",
     "", "", ""),
    ({"stop": {"running": True}}, 6, "stopping", "Aligned.", "", "", ""),
    ({"camera": {"state": "lost"}, "following": {"state": "running", "name": "M1"}, "mount": {"moving": True}}, 1, "following M1",
     "The mount still follows M1. The camera does not answer", "", "camera-connect", "follow"),
    ({"calibration": {"state": "idle", "message": "The mount was not where it should be."}}, 3, "ready, standing still",
     "The mount was not where it should be. Is all of this so?", "takes about 3 min", "setup-start", ""),
    ({"mount": {"moving": True}}, 6, "moving", "Aligned.", "", "", ""),
])
def test_the_guide_says_what_happens_and_the_one_next_step(page, changes, step, mount, said, time_, go, other):
    got = page.js(f"{GUIDE}({json.dumps(changes)})")
    assert got[:2] == [step, mount] and said in got[2] and got[4:] == [go, other], got
    assert got[3].startswith(time_) and bool(got[3]) == bool(time_), got


def test_every_button_of_the_guide_exists_and_has_its_reason(page):
    missing = page.js("Object.keys(PRESS).filter(id => !document.getElementById(id)?.onclick)")
    used = page.js("[...document.querySelector('script[src*=app]') && guide.toString().matchAll(/button\\([^)]*?\"([a-z]+-[a-z]+|follow|calibrate)\"/g)].map(m => m[1])")
    assert missing == [] and used and set(used) <= set(page.js("Object.keys(PRESS)"))


def test_no_button_is_on_the_page_twice(page):
    """The guide's button is not shown a second time below, it still works, and it comes back when the guide moves on."""
    page.js("openTab('setup')")
    got = page.js("""(() => { const was = status, seen = [], shown = id => document.getElementById(id).getClientRects().length > 0;
      const more = changes => { status = { ...was }; for (const k in changes) status[k] = { ...was[k], ...changes[k] }; render(); };
      try {
        more({ camera: { state: "off" } }); seen.push(document.getElementById("guide-go").textContent, shown("guide-go"), shown("camera-connect"));
        more({ mount: { state: "off" }, camera: { state: "off" } });
        seen.push(document.getElementById("guide-go").textContent, shown("mount-connect"), shown("camera-connect"));
        return seen;
      } finally { status = was; render(); } })()""")
    assert got == ["Connect camera", True, False, "Connect mount and camera", True, True]


def test_a_double_click_on_the_guide_does_not_press_the_next_step(page):
    """After "Yes, it was level" the same place says "calibrate", which moves the mount."""
    s = page.session
    s._level_ok = False
    try:
        wait_until(lambda: page.js("document.querySelector('#guide-go').textContent === 'Yes, it was level' && !document.querySelector('#guide-go').disabled"))
        got = page.js("""(async () => { const go = document.querySelector('#guide-go'), asked = [], fetch0 = window.fetch;
          window.fetch = (url, o) => { if (o?.method) asked.push(url); return o?.method ? new Promise(() => {}) : fetch0(url, o); };
          try { go.click();
            status = { ...status, mount: { ...status.mount, level_ok: true, calibrate: true, camera_on: false }, calibration: { ...status.calibration, state: 'idle' },
                       reasons: { ...status.reasons, calibrate: '' } };
            render(); const second = [go.textContent, go.disabled]; go.disabled = false; go.click(); return [asked, ...second];
          } finally { window.fetch = fetch0; } })()""")
        assert got == [["/api/mount/confirm-level"], "Yes, set it up", True]
    finally:
        s.confirm_level()


def test_a_target_that_was_not_done_stays_on_top_until_it_was_seen(page):
    s = page.session
    s.queue.add("M31", 5, None)              # past the check for the catalogue, which this page does not have
    hidden = lambda: page.js("document.querySelector('#guide-missed').hidden")
    try:
        s.queue.targets[0].state, s.queue.targets[0].reason = "failed", "It is too low."
        wait_until(lambda: not hidden())
        assert page.js("document.querySelector('#guide-missed-text').textContent").startswith("Not done: M31 (It is too low).")
        page.js("document.querySelector('#guide-missed-ok').click()")
        assert hidden()
        s.queue.again(s.queue.targets[0].id)                                       # and it fails once more
        wait_until(lambda: page.js("status.queue.targets[0].state") == "waiting")
        s.queue.targets[0].state = "failed"
        wait_until(lambda: not hidden())
    finally:
        s.queue.remove(s.queue.targets[0].id)


def test_what_the_guide_remembers(page):
    got = page.js("""(() => { const was = [stopped, endedLast, stopFailed], idle = status;
      const run = (key, state) => ({ ...idle, [key]: { ...idle[key], state, message: "why", name: "M1" } });
      const base = { ...idle, mount: { ...idle.mount, moving: false, held: null }, stop: { unconfirmed: false, running: false },
                     place: { ...idle.place, site: { lat_deg: 1, lon_deg: 1, height_m: 0 }, time_ok: true } }, seen = [];
      try {
        stopFailed = null; stopped = true;
        noteChanges(run("queue", "running"), run("queue", "running")); seen.push(stopped);       // still winding down after STOP
        seen.push(guide(base).text.startsWith("Stopped."), guide({ ...base, mount: { ...base.mount, moving: true } }).text.startsWith("Stopped."),
                  guide({ ...base, stop: { unconfirmed: true } }).text.startsWith("Stopped."));
        noteChanges(idle, run("centring", "running")); seen.push(stopped);
        noteChanges(run("centring", "running"), run("centring", "failed")); seen.push(endedLast);
        noteChanges(run("queue", "running"), run("queue", "done")); seen.push(endedLast);
        return seen;
      } finally { [stopped, endedLast, stopFailed] = was; } })()""")
    assert got == [True, True, False, False, False, "centring", "queue"]


def test_the_result_is_shown_also_when_the_page_missed_the_run(page):
    """A short run, or one that ended while there was no connection: the next status says done, with new photos."""
    got = page.js("""(() => { const was = [status, pinned, awaiting, endedLast], receive = socket.onmessage, idle = structuredClone(status), seen = [];
      const run = (state, photo) => ({ ...idle.sequence, state, taken: photo ? 1 : 0, photos: photo ? [{ ...idle.sequence.photos[0], id: photo, n: 1, name: "x" }] : [] });
      const point = photo => ({ n: 1, state: "solved", photo });
      const tell = changes => { receive({ data: JSON.stringify({ ...idle, ...changes }) }); return pinned; };
      try {
        const none = { sequence: run("idle"), stack: { ...idle.stack, state: "idle", photo: null },
                       centring: { ...idle.centring, state: "idle", points: [] }, alignment: { ...idle.alignment, state: "idle", points: [] } };
        tell(none); pinned = null;
        const done = { ...none, sequence: run("done", 9001) }, stack = { ...idle.stack, state: "done", photo: 9002 };
        seen.push(tell({ ...done, stack }));                               // both at once
        pinned = null; seen.push(tell({ ...done, stack }));                // the same again: the person looks at live view
        tell(none); pinned = null;
        seen.push(tell({ ...done, stack: { ...stack, state: "finishing" } }), tell({ ...done, stack }));
        tell(none); pinned = null;
        seen.push(tell({ ...none, centring: { ...none.centring, state: "done", points: [point(9003)] } }));
        tell(none); pinned = null;
        seen.push(tell({ ...none, alignment: { ...none.alignment, state: "done", points: [point(9004)] } }));
        const aimed = { ...none.centring, state: "failed", name: "M1", message: "why", points: [point(9005)] };
        const target = { id: 1, name: "M1", minutes: 1, shutter: null, state: "waiting", reason: "", spent_s: 0, taken: 0 };
        const queue = (state, message, target) => ({ ...idle.queue, state, message, targets: [target] });
        const waits = queue("idle", "", target), over = queue("done", "1 done", { ...target, state: "done", spent_s: 60, taken: 2 });
        tell({ ...none, queue: waits }); pinned = null; endedLast = "centring";
        seen.push(tell({ ...none, queue: over, centring: aimed, sequence: run("done", 9006) }), endedLast);     // slept through a queue
        tell({ ...none, queue: over }); endedLast = "centring";
        tell({ ...none, queue: { ...over, targets: [...over.targets, { ...target, id: 2 }] } }); seen.push(endedLast);         // only edited
        tell(none); pinned = null;
        seen.push(tell({ ...none, centring: aimed, sequence: run("running", 9006) }));                          // another one goes on
        return seen;
      } finally { [status, pinned, awaiting, endedLast] = was; render(); } })()""")
    assert got == ["stack", None, 9001, "stack", 9003, 9004, 9006, "queue", "centring", None]


def test_without_a_connection_the_page_does_not_say_what_the_mount_does(page):
    line = page.js("""(() => { const was = lastMessage; lastMessage = -1e9; render();
      try { return [document.querySelector('#mount-line').textContent, document.querySelector('#guide').hidden]; }
      finally { lastMessage = was; render(); } })()""")
    assert line == ["Mount: unknown, no connection", True]


def test_stop_is_answered_in_the_guide(page):
    wait_until(lambda: not page.js("document.querySelector('#guide').hidden"), 10)
    page.js("document.querySelector('#stop').click()")
    wait_until(lambda: "Stopped. The mount stands still." in page.js("document.querySelector('#guide-text').textContent"))


def test_the_calibration_step(page):
    s = page.session
    parts, run = s.parts, s.calibration

    def text(name):
        return page.js(f"document.querySelector('#{name}').textContent")

    def hidden(name):
        return page.js(f"document.querySelector('#{name}').hidden")
    try:
        s.parts = dataclasses.replace(parts, calibrate=True)
        wait_until(lambda: not hidden("calibration"))
        assert "cables loose" in text("calibration-text") and hidden("camera-on")
        run.checks = [Check("Following, up", 9 / 3600, 30 / 3600), Check("GoTo", 0.2, 0.1)]
        run.state, run.message = "failed", "Outside the limit: GoTo."
        wait_until(lambda: "Outside the limit: GoTo." in text("calibration-text"))
        rows = page.js("[...document.querySelectorAll('#calibration-checks li')].map(e => [e.textContent, e.className])")
        assert rows == [["Following, up: 9\u2033 (limit 30\u2033)", ""],
                        ["GoTo: 0.20\u00b0 (limit 0.10\u00b0), outside the limit", "problem"]]
        assert hidden("camera-on") and not s._camera_on
        run.state, run.message = "done", ""
        wait_until(lambda: not hidden("camera-on"))
        page.js("document.querySelector('#camera-on').click()")
        wait_until(lambda: s._camera_on and hidden("camera-on"))
        assert page.js("document.documentElement.scrollWidth <= innerWidth")
    finally:
        s.parts, s._camera_on = parts, False
        run.checks, run.state, run.message = [], "idle", ""


def test_nothing_can_be_done_or_breaks_before_the_first_status(page):
    """Last in this file: it loads the page again, with every message held back for 3 s."""
    page.command("Page.enable")
    page.command("Page.addScriptToEvaluateOnNewDocument", source="""
        const plain = Object.getOwnPropertyDescriptor(WebSocket.prototype, 'onmessage'), start = performance.now();
        Object.defineProperty(WebSocket.prototype, 'onmessage', { set(f) { plain.set.call(this,
            e => setTimeout(() => f(e), Math.max(0, 3000 - (performance.now() - start)))); } });""")
    jogs = page.session.fm.count("jog")
    page.command("Page.reload")
    wait_until(lambda: page.js("document.readyState === 'complete' && typeof socket !== 'undefined'"
                               " && socket?.readyState === 1"), 10)
    free = page.js("""[...document.querySelectorAll('button, select, input')].filter(e => !e.disabled && e.offsetParent)
        .map(e => e.id)""")
    assert set(free) == {"object-search", "only-kind", "only-bright", "only-high", "only-way", "queue-minutes", "queue-shutter",      # to type in; nothing is sent
                         "night", "stop", "fold-devices", "fold-targets", "tab-object", "tab-queue", "tab-setup", "tab-mount", "tab-camera"}
    page.js("document.querySelector('#pad').focus()")
    page.key("ArrowUp", 38)
    page.key("ArrowUp", 38, "keyUp")
    # even a click that gets past `disabled` does nothing; "Use here" only opens a new connection
    page.js("""for (const b of document.querySelectorAll('button:not(#take-over)')) { b.disabled = false;
        b.dispatchEvent(new PointerEvent('pointerdown', { button: 0, pointerId: 1 })); b.click(); }""")
    assert "loading" in page.js("document.querySelector('#mount-line').textContent")      # still before the status
    assert [e["exception"]["description"] for e in page.errors if "setPointerCapture" not in str(e)] == []
    page.errors.clear()
    wait_until(lambda: "ready" in page.js("document.querySelector('#mount-line').textContent"), 10)
    assert page.session.fm.count("jog") == jogs
