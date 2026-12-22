"""A fake Celestron AUX bus on localhost for testing the mount probe.

Behaves like the WiFi module as INDI describes it: echoes every packet it
receives, sends junk bytes and unrelated traffic, and keeps moving an axis
until told to stop (also after the client disconnects).
"""
from __future__ import annotations

import socket
import threading
import time

from spikes import auxproto as aux
from spikes.auxproto import Cmd, Dev, Packet

# deg/s per fixed rate 0-9 (rough NexStar figures; only the shape matters here)
RATE_DEG_S = [0, 0.002, 0.004, 0.008, 0.017, 0.033, 0.5, 1.0, 2.0, 4.0]


class FakeMount:
    def __init__(self, direction=None, echo=True, die_on_first_move=False,
                 ack_data=b"", short_pos_while_moving=False, ignore_stop=False):
        self.ignore_stop = ignore_stop                # a broken mount: rate-0 moves are acked but ignored
        self.direction = {Dev.AZM: 1, Dev.ALT: 1, **(direction or {})}
        self.echo = echo
        self.die_on_first_move = die_on_first_move
        self.ack_data = ack_data                  # the real SE over USB acks with b"\x01"
        self.short_pos_while_moving = short_pos_while_moving
        self.pos = {Dev.AZM: aux.deg_to_steps(10.0), Dev.ALT: aux.deg_to_steps(20.0)}
        self.speed = {Dev.AZM: 0.0, Dev.ALT: 0.0}       # deg/s, signed
        self.t = time.monotonic()
        self.received: list[Packet] = []
        self.lock = threading.Lock()
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    # -- motion model --
    def _advance(self):
        now = time.monotonic()
        dt, self.t = now - self.t, now
        for ax in self.pos:
            steps = self.speed[ax] * dt * aux.STEPS_PER_REV / 360.0
            self.pos[ax] = round(self.pos[ax] + steps) % aux.STEPS_PER_REV

    def deg(self, ax) -> float:
        with self.lock:
            self._advance()
            return aux.steps_to_deg(self.pos[ax])

    def moving(self) -> bool:
        with self.lock:
            return any(self.speed.values())

    # -- server --
    def _serve(self):
        self.srv.settimeout(0.1)
        while not self._stop.is_set():
            try:
                conn, _ = self.srv.accept()
            except socket.timeout:
                continue
            self._handle(conn)

    def _handle(self, conn):
        dec = aux.StreamDecoder()
        conn.settimeout(0.1)
        with conn:
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    return
                if not chunk:
                    return
                for p in dec.feed(chunk):
                    with self.lock:
                        self.received.append(p)
                    if self.die_on_first_move and p.cmd in (Cmd.MOVE_POS, Cmd.MOVE_NEG) and p.data != b"\x00":
                        self.die_on_first_move = False
                        self._apply(p)
                        return                      # drop the link while moving
                    out = b"\x00\xff"                # junk before every answer
                    if self.echo:
                        out += p.encode()
                    out += Packet(Dev.BAT, Dev.ANY, 0x10, b"\x01").encode()   # unrelated traffic
                    reply = self._apply(p)
                    if reply is not None:
                        out += reply.encode()
                    try:
                        conn.sendall(out)
                    except OSError:
                        return

    def _apply(self, p: Packet) -> Packet | None:
        with self.lock:
            self._advance()
            def r(data=b""):
                return Packet(p.dst, p.src, p.cmd, data)
            if p.cmd == Cmd.GET_VER:
                return {Dev.AZM: r(bytes([7, 11, 0x13, 0x88])), Dev.ALT: r(bytes([7, 11, 0x13, 0x88])),
                        Dev.WIFI: r(bytes([1, 2, 0, 3]))}.get(p.dst)
            if p.dst not in self.pos:
                return None
            if p.cmd == Cmd.GET_POSITION:
                if self.short_pos_while_moving and self.speed[p.dst]:
                    return r(b"\x00\x00")         # malformed: 2 bytes instead of 3
                return r(aux.int_to_bytes(self.pos[p.dst], 3))
            if p.cmd == Cmd.GET_MODEL:
                return r(b"\x16\x87")
            if p.cmd in (Cmd.MOVE_POS, Cmd.MOVE_NEG):
                sign = 1 if p.cmd == Cmd.MOVE_POS else -1
                if self.ignore_stop and p.data[0] == 0:
                    return r(self.ack_data)
                self.speed[p.dst] = sign * self.direction[p.dst] * RATE_DEG_S[p.data[0]]
                return r(self.ack_data)
            if p.cmd == Cmd.SET_POS_GUIDERATE:
                return r(self.ack_data)
            return None

    def close(self):
        self._stop.set()
        self._thread.join(timeout=2)
        self.srv.close()


class FakeHandControl(FakeMount):
    """The same mount behind the NexStar+ hand control: NexStar commands, "P" passthrough.

    `reply_delay` delays every reply; `mute_after_move` obeys but never answers again once an axis
    has moved; `dead_motors` never answers for the motors (one extra byte, then '#').
    """

    def __init__(self, reply_delay=0.0, mute_after_move=False, dead_motors=False, **kw):
        self.reply_delay, self.mute_after_move, self.dead_motors = reply_delay, mute_after_move, dead_motors
        self.mute = False
        self.log: list[tuple[float, Packet]] = []
        super().__init__(**kw)

    def _handle(self, conn):
        buf = b""
        conn.settimeout(0.1)
        with conn:
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    return
                if not chunk:
                    return
                buf += chunk
                while buf and len(buf) >= (need := {b"K": 2, b"P": 8}.get(buf[:1], 1)):
                    cmd, buf = buf[:need], buf[need:]
                    if cmd[:1] == b"P":
                        p = Packet(Dev.APP, cmd[2], cmd[3], cmd[4:4 + cmd[1] - 1])
                        with self.lock:
                            self.received.append(p)
                            self.log.append((time.monotonic(), p))
                        is_move = p.cmd in (Cmd.MOVE_POS, Cmd.MOVE_NEG) and p.data != b"\x00"
                        r = None if self.dead_motors else self._apply(p)
                        if is_move and self.die_on_first_move:
                            self.die_on_first_move = False
                            return
                        self.mute = self.mute or (is_move and self.mute_after_move)
                        out = b"\x00" * (cmd[7] + 1) + b"#" if r is None else r.data[:cmd[7]] + b"#"
                    else:
                        out = {b"K": cmd[1:] + b"#", b"V": b"\x05\x1f#"}.get(cmd[:1], b"")
                    if self.mute:
                        continue
                    time.sleep(self.reply_delay)
                    try:
                        conn.sendall(out)
                    except OSError:
                        return
