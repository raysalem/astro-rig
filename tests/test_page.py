"""The page's own JavaScript in a real browser: everything that must let go of an arrow does."""
import socket
import threading
import time

import pytest
from browser import Page, find_browser
from fake_ports import make_session, wait_until

from astro_rig.session.place import Place, Site

pytest.importorskip("websockets")
uvicorn = pytest.importorskip("uvicorn")
pytestmark = pytest.mark.skipif(find_browser() is None, reason="needs Chrome or Edge")

UP = "[data-arrow=ArrowUp]"


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    from astro_rig.web.server import create_app
    tmp = tmp_path_factory.mktemp("page")
    session = make_session(tmp, place=Place(tmp / "site.json"), sun_alt=lambda site, when: 30.0)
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
                               p.mouse("mouseMoved", "h2")),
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


def test_site_form_and_time_lead_to_the_sun_warning(page):
    def text(name):
        return page.js(f"document.querySelector('#{name}').textContent")
    assert "not entered" in text("site-text") and "Enter the site" in text("sun")
    page.js("""document.querySelector('#site-change').click();
        document.querySelector('#site-lat').value = '-12.5'; document.querySelector('#site-lon').value = '30.25';
        document.querySelector('#site-form').requestSubmit()""")
    wait_until(lambda: "12.50\u00b0 S, 30.25\u00b0 E" in text("site-text"))
    assert page.session.place.site == Site(-12.5, 30.25, 0)
    page.js("document.querySelector('#time-ok').click()")
    wait_until(lambda: text("sun").startswith("The Sun is up"))
    assert page.js("document.querySelector('#sun').className") == "warning"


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
    assert set(free) == {"night", "stop", "tab-align", "tab-object", "tab-photos"}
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
