"""LOS-598. Static compatibility, power limits and CSV against the C++ meter."""

from dataclasses import replace

import pytest

from reports.energy import audit, frames, received
from simlib import find_sim_host
from simlib.battery import Battery
from simlib.vesc import VescDrive
from simlib.vesc_config import HIMOTO_SIL

PACK = Battery(3, 0.5, ((0, 9.9), (0.5, 11.5), (1, 12.6)))
BENCH = replace(HIMOTO_SIL, source="bench")


def test_dynamic_pack_uses_single_resistance_and_obeys_limits():
    dynamic = VescDrive(BENCH, PACK)
    static = VescDrive(BENCH)
    for d in (dynamic, static):
        d.command(4)
        d.step(0.002, 0, 45, 0.03)
    assert dynamic.last == static.last
    assert dynamic.last.vbus == pytest.approx(11.5 - 0.05 * dynamic.last.ibat)
    assert 0 < dynamic.last.ibat <= BENCH.discharge_a
    assert dynamic.battery.soc < PACK.soc
    assert dynamic.read_values()["voltage_dv"] == int(10 * dynamic.last.vbus)
    dynamic.command(-3, brake=True)
    dynamic.step(0.002, 0, 45, 0.03)
    assert dynamic.last.ibat >= -1e-10
    assert static.battery is None
    regen = VescDrive(replace(BENCH, charge_a=1), PACK)
    regen.command(-3, brake=True)
    regen.step(0.002, 0, 45, 0.03)
    assert -1.00001 <= regen.last.ibat < 0
    assert regen.battery.soc > PACK.soc


def test_sag_and_recovery():
    p = PACK.parameters(BENCH)
    assert p.voc_v - 5 * p.battery_ohm == 11.25
    assert PACK.advance(0, 100).soc == 0.5
    with pytest.raises(ValueError):
        Battery(3, 0, ((0, 12), (1, 11)))


@pytest.mark.skipif(not find_sim_host(), reason="sim_host unavailable")
def test_independent_csv_with_repeats_and_gap():
    rows = list(frames(find_sim_host(), received()))
    assert rows[-1]["energy_segment"] == 2
    assert rows[-1]["missing_s"] == pytest.approx(0.14, abs=0.003)
    assert rows[-1]["pack_id"] == 17
    for *_, value, esp, diff, pct in audit(row for row in rows for _ in range(10)):
        assert value > 0 and esp > 0
        assert diff < 1e-7 and pct <= 0.5
    with pytest.raises(ValueError):
        list(audit(rows[:2] + rows[3:]))


@pytest.mark.skipif(not find_sim_host(), reason="sim_host unavailable")
def test_exact_windows():
    data = ((1000 + 20000 * i, i, 1, 12, 5 if i <= 6000 else -2) for i in range(7501))
    *_, end = frames(find_sim_host(), data)
    for field, want in (
        ("out_ah", 1 / 6),
        ("in_ah", 1 / 60),
        ("out_wh", 2),
        ("in_wh", 0.2),
        ("pack_soc", 0.75),
    ):
        assert end[field] == pytest.approx(want, rel=0.001)


def test_resistance_uses_settled_external_steps():
    from reports.pack_steps import resistance

    rows = []
    for phase, amp, offset in (("before", 0, 0), ("after", 5, 200)):
        for k in range(6):
            rows.append(
                {
                    "step": "pulse",
                    "phase": phase,
                    "pack_a": amp,
                    "valid": 1,
                    "ts_ms": offset + 20 * k,
                    "soc_ref": 0.5,
                    "esc_v_in": 10 if k == 1 else 11.5 - amp * 0.05,
                }
            )
    assert resistance(rows) == pytest.approx((0.05, 1))
    with pytest.raises(ValueError):
        resistance([dict(r, pack_a=0.1) for r in rows])
