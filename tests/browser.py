"""A headless Chrome or Edge driven over its debugging port, for tests that need the page's JavaScript."""
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

PLACES = [Path(os.environ.get(v, "C:/none")) / p for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")
          for p in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe")]


def find_browser() -> str | None:
    names = ("google-chrome", "chromium", "chromium-browser", "microsoft-edge")
    return next((str(p) for p in PLACES if p.exists()), None) or next(filter(None, map(shutil.which, names)), None)


class Page:
    """One tab. `profile` is an empty folder, so the user's own browser is not touched."""

    def __init__(self, exe: str, profile: Path, url: str):
        from websockets.sync.client import connect
        self._process = subprocess.Popen(
            [exe, "--headless=new", "--remote-debugging-port=0", "--remote-allow-origins=*", "--no-first-run",
             "--no-default-browser-check", f"--user-data-dir={profile}", "--window-size=1300,900", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._ws, self._n, self.errors = None, 0, []
        try:
            port = self._wait(lambda: (profile / "DevToolsActivePort").read_text().split()[0])
            tabs = self._wait(lambda: json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=5)))
            url_ws = next(t for t in tabs if t["type"] == "page")["webSocketDebuggerUrl"]
            self._ws = connect(url_ws, max_size=None).__enter__()
            self.command("Runtime.enable")
            self.command("Emulation.setFocusEmulationEnabled", enabled=True)
            self.command("Page.navigate", url=url)
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _wait(get, seconds=20):
        end = time.monotonic() + seconds
        while True:
            try:
                return get()
            except (OSError, IndexError, ValueError):
                if time.monotonic() > end:
                    raise
                time.sleep(0.1)

    def command(self, method: str, **params):
        self._n += 1
        self._ws.send(json.dumps({"id": self._n, "method": method, "params": params}))
        while True:
            reply = json.loads(self._ws.recv(timeout=15))
            if reply.get("method") == "Runtime.exceptionThrown":
                self.errors.append(reply["params"]["exceptionDetails"])
            if reply.get("id") == self._n:
                assert "error" not in reply, reply
                return reply["result"]

    def js(self, expression: str):
        return self.command("Runtime.evaluate", expression=expression, returnByValue=True,
                            awaitPromise=True)["result"].get("value")

    def mouse(self, kind: str, selector: str) -> None:
        x, y = self.js(f"(() => {{ const r = document.querySelector('{selector}').getBoundingClientRect();"
                       "return [r.x + r.width / 2, r.y + r.height / 2]; })()")
        self.command("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)

    def key(self, name: str, code: int, kind: str = "keyDown") -> None:
        self.command("Input.dispatchKeyEvent", type=kind, key=name, code=name, windowsVirtualKeyCode=code)

    def close(self) -> None:
        if self._ws:
            try:
                self.command("Browser.close")
            except Exception:
                pass
        try:
            self._process.wait(5)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(5)
