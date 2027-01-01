"""LOS-599, firmware replay through the actual v5 UDP/CSV decoder."""

import struct

import pytest
from reports.protection import CASES, UDP, replay
from simlib import find_sim_host


@pytest.mark.skipif(not find_sim_host(), reason="sim_host missing")
@pytest.mark.parametrize("case", CASES)
def test_guard(case):
    rows = list(replay(find_sim_host(), case))

    def at(t):
        return rows[t // 2]

    assert at(320)["guard_after"] == pytest.approx(0.9)
    for r in rows:
        if r["guard_state"] in (0, 4, 5):
            assert r["guard_pulse"] == 1500 and r["guard_after"] == 0
        assert abs(r["guard_after"]) <= r["guard_forward"]
    if case in ("brief", "vesc"):
        assert not any(r["guard_first"] for r in rows)
        assert at(780)["guard_state"] in (1, 2)
    if case in ("heat", "sag", "overload"):
        assert 0 < at(780)["guard_after"] < 0.9
        assert at(860)["guard_after"] == at(780)["guard_after"]
        assert at(2300)["guard_after"] == pytest.approx(0.9)
    if case in ("charge", "overvoltage", "stall", "reverse", "fault", "early"):
        t = {"stall": 700, "reverse": 962, "early": 340}.get(case, 400)
        assert at(t - 2)["guard_state"] != 5
        assert at(t)["guard_state"] == 5
        assert at(2398)["guard_state"] == 5
    if case in ("early", "reverse"):
        assert at(t)["guard_first"] == 1 << 17
        assert at(t)["esc_erpm"] == (-498 if case == "early" else -655)
    if case == "reverse":
        assert at(960)["esc_erpm"] == -292
        assert at(980)["esc_erpm"] == -655
    if case == "fault":
        assert at(990)["guard_fault"] == 249
    if case == "loss":
        assert at(660)["guard_after"] <= 0.201
        assert at(738)["guard_after"] > 0
        assert at(740)["guard_after"] == 0
        assert at(2398)["guard_state"] == 0
    if case == "combined":
        assert at(600)["guard_after"] == 0
        assert at(760)["guard_reasons"] & 0x44005 == 0x44005


def test_v4_energy_fields_preserved():
    b = bytearray(360)
    b[329] = 1
    struct.pack_into("<f", b, 288, 42.0)
    _, values = UDP["decode_packet"](struct.pack("<2sBI", b"RT", 4, 1) + b)
    fields = dict(zip(UDP["FIELD_NAMES"], values, strict=True))
    assert fields["esc_w"] == 42.0
    assert fields["guard_state"] is None
