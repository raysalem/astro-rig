import pytest

from spikes import auxproto as aux
from spikes.auxproto import Cmd, Dev, Packet


def hx(s: str) -> bytes:
    return bytes.fromhex(s)


# Vectors worked by hand from the packet rule (len = 3 + data, cs = -(sum len..data)).
VECTORS = [
    (Packet(Dev.APP, Dev.AZM, Cmd.GET_POSITION), "3b 03 20 10 01 cc"),
    (Packet(Dev.APP, Dev.ALT, Cmd.MOVE_POS, b"\x09"), "3b 04 20 11 24 09 9e"),
    (Packet(Dev.AZM, Dev.APP, Cmd.GET_POSITION, hx("123456")), "3b 06 10 20 01 12 34 56 2d"),
    (Packet(Dev.APP, Dev.AZM, Cmd.GET_VER), "3b 03 20 10 fe cf"),
]


@pytest.mark.parametrize("pkt,wire", VECTORS)
def test_encode_vectors(pkt, wire):
    assert pkt.encode() == hx(wire)


@pytest.mark.parametrize("pkt,wire", VECTORS)
def test_decode_vectors(pkt, wire):
    assert aux.decode(hx(wire)) == pkt


def test_checksum_makes_sum_zero():
    raw = Packet(Dev.APP, Dev.ALT, Cmd.GOTO_FAST, hx("abcdef")).encode()
    assert sum(raw[1:]) & 0xFF == 0


@pytest.mark.parametrize("bad,why", [
    ("3b 03 20 10 01 cd", "checksum"),
    ("3c 03 20 10 01 cc", "preamble"),
    ("3b 04 20 10 01 cc", "length"),
    ("3b 02 20 10 01 cd", "length"),
    ("3b 03 20 10", "short"),
])
def test_decode_rejects(bad, why):
    with pytest.raises(aux.AuxError, match=why):
        aux.decode(hx(bad))


def test_encode_rejects_long_data():
    with pytest.raises(aux.AuxError):
        Packet(Dev.APP, Dev.AZM, Cmd.GET_VER, bytes(253)).encode()


def test_int_bytes_roundtrip_and_limits():
    assert aux.int_to_bytes(0x123456, 3) == hx("123456")
    assert aux.int_to_bytes(0xFFFF, 2) == hx("ffff")
    assert aux.bytes_to_int(hx("123456")) == 0x123456
    with pytest.raises(aux.AuxError):
        aux.int_to_bytes(256, 1)
    with pytest.raises(aux.AuxError):
        aux.int_to_bytes(-1, 3)
    with pytest.raises(aux.AuxError):
        aux.int_to_bytes(1, 4)


def test_stream_decoder_junk_partial_and_bad_checksum():
    a = Packet(Dev.APP, Dev.AZM, Cmd.GET_POSITION).encode()        # echo
    b = Packet(Dev.AZM, Dev.APP, Cmd.GET_POSITION, hx("000100")).encode()
    corrupt = bytearray(b)
    corrupt[-1] ^= 0xFF
    stream = b"\x00\xff" + a + bytes(corrupt) + b
    dec = aux.StreamDecoder()
    got = []
    for i in range(0, len(stream), 3):            # feed in 3-byte chunks
        got += dec.feed(stream[i:i + 3])
    assert [str(p) for p in got] == [str(aux.decode(a)), str(aux.decode(b))]
    assert dec.skipped >= 2 and dec.bad >= 1 and dec.pending == 0


def test_stream_decoder_keeps_partial():
    raw = Packet(Dev.ALT, Dev.APP, Cmd.SLEW_DONE, b"\xff").encode()
    dec = aux.StreamDecoder()
    assert dec.feed(raw[:4]) == []
    assert dec.pending == 4
    (p,) = dec.feed(raw[4:])
    assert aux.parse_slew_done(p) is True


def test_reply_matching_ignores_echo():
    req = aux.get_position(Dev.ALT)
    assert not req.is_reply_to(req)                          # echo of our own packet
    assert Packet(Dev.ALT, Dev.APP, Cmd.GET_POSITION, hx("000000")).is_reply_to(req)
    assert not Packet(Dev.AZM, Dev.APP, Cmd.GET_POSITION, hx("000000")).is_reply_to(req)


def test_move_and_stop_builders():
    assert aux.move(Dev.AZM, 7) == Packet(Dev.APP, Dev.AZM, Cmd.MOVE_POS, b"\x07")
    assert aux.move(Dev.ALT, -3) == Packet(Dev.APP, Dev.ALT, Cmd.MOVE_NEG, b"\x03")
    assert aux.move(Dev.ALT, 0).data == b"\x00"
    with pytest.raises(aux.AuxError):
        aux.move(Dev.AZM, 10)
    with pytest.raises(aux.AuxError):
        aux.move(Dev.FOCUS, 1)
    stops = aux.stop_all()
    assert {p.dst for p in stops} == {Dev.AZM, Dev.ALT}
    assert all(p.data in (b"\x00", b"\x00\x00\x00") for p in stops)
    assert [p.cmd for p in aux.stop(Dev.AZM)] == [Cmd.MOVE_POS, Cmd.SET_POS_GUIDERATE]
    assert [(p.dst, p.cmd) for p in stops[:2]] == [(Dev.AZM, Cmd.MOVE_POS), (Dev.ALT, Cmd.MOVE_POS)]


def test_goto_wraps_steps():
    assert aux.goto(Dev.AZM, aux.STEPS_PER_REV + 5).data == hx("000005")
    assert aux.goto(Dev.AZM, 1, fast=False).cmd == Cmd.GOTO_SLOW


def test_parsers():
    assert aux.parse_version(Packet(Dev.AZM, Dev.APP, Cmd.GET_VER, hx("070b1388"))) == "7.11.5000"
    assert aux.parse_version(Packet(Dev.HC, Dev.APP, Cmd.GET_VER, hx("0510"))) == "5.16"
    assert aux.parse_position(Packet(Dev.AZM, Dev.APP, Cmd.GET_POSITION, hx("400000"))) == 1 << 22
    assert aux.parse_slew_done(Packet(Dev.AZM, Dev.APP, Cmd.SLEW_DONE, b"\x00")) is False
    with pytest.raises(aux.AuxError):
        aux.parse_position(Packet(Dev.AZM, Dev.APP, Cmd.GET_POSITION, hx("0000")))


def test_angles():
    assert aux.steps_to_deg(1 << 22) == 90.0
    assert aux.deg_to_steps(90.0) == 1 << 22
    assert aux.deg_to_steps(-90.0) == 3 << 22
    assert aux.deg_to_steps(360.0) == 0
    assert aux.delta_deg(aux.deg_to_steps(359.0), aux.deg_to_steps(1.0)) == pytest.approx(2.0, abs=1e-4)
    assert aux.delta_deg(aux.deg_to_steps(1.0), aux.deg_to_steps(359.0)) == pytest.approx(-2.0, abs=1e-4)
