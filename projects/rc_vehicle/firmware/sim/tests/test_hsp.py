"""LOS-595. E1 calibration fixtures and full vehicle runs (SI)."""

import math
from dataclasses import replace

import numpy as np
import pytest

from simlib import ClosedLoopSim, VehicleModel, find_sim_host, get_profile
from simlib.driveline import Gears, Rotation, catalog_vesc, speeds
from simlib.hsp_bench import maneuver

P = get_profile("hsp_94123_bench")
G = Gears.from_params(P)
DT = 0.002


def test_catalog():
    assert G.ratios == pytest.approx([1102 / 169] * 2)
    assert Gears.from_params(replace(P, pinion_teeth=20)).ratios == pytest.approx(
        np.array(G.ratios) * 1.3
    )
    rpm = math.pi / 30
    w = speeds(G, [1690 * rpm] * 4)
    assert [w.motor / rpm, w.erpm, w.shaft / rpm] == pytest.approx([11020, 11020, 4940])
    assert w.carriers[0] * P.wheel_radius_m == pytest.approx(5.75, abs=0.002)
    w = speeds(G, [100 * rpm, -100 * rpm, 0, 0])
    assert w.motor == 0 and w.modes == pytest.approx([-100 * rpm, 0])
    with pytest.raises(ValueError):
        speeds(Gears.from_params(replace(P, lock_front=1)), w.wheels)
    for k, v in {
        "pinion_teeth": 0,
        "rear_ring_teeth": 0,
        "rear_drive_teeth": 12.5,
        "shaft_inertia": -1,
        "inertia_scale_rr": 0,
        "motor_pole_pairs": 0.5,
        "lock_rear": 2,
    }.items():
        with pytest.raises(ValueError):
            replace(P, **{k: v})


def test_quasistatic():
    t = 0.1 * G.ratio
    w, tau, z = Rotation(replace(P, shaft_damping=0), [25] * 4, DT, t).finish(
        np.full(4, t / (4 * P.wheel_radius_m)), 0
    )
    assert w == pytest.approx([25] * 4)
    assert sum(tau) == pytest.approx(0.652071, abs=1e-6)
    assert tau == pytest.approx([0.163018] * 4, abs=1e-6)
    assert z.motor_w == pytest.approx(tau @ w)


@pytest.mark.parametrize("sign", [-1, 1])
def test_unequal_gears_inertia_and_work(sign):
    p = replace(
        P,
        rear_ring_teeth=39,
        inertia_scale_fl=1.6,
        inertia_scale_rr=0.7,
        diff_damping_front=0.0001,
    )
    g = Gears.from_params(p)
    assert g.ratios[1] > g.ratios[0]
    with pytest.raises(ValueError):
        speeds(g, [10] * 4)
    initial = np.array([8, 12, 10 * g.k - 3, 10 * g.k + 3]) * sign
    r = Rotation(p, initial, DT, 0.08)
    load = np.array([0.3, -1, 0.4, 0.7])
    w, tau, z = r.finish(load, 0)
    assert z.residual < 1e-10
    assert z.speeds.carriers[1] == pytest.approx(g.k * z.speeds.carriers[0])
    assert tau[0] - tau[1] == pytest.approx(
        2 * p.diff_damping_front * (w[1] - w[0]), abs=1e-12
    )
    assert tau[2] == pytest.approx(tau[3], abs=1e-12)

    def energy(x):
        a = speeds(g, x)
        return 0.5 * (
            p.rotor_inertia * a.motor**2
            + p.shaft_inertia * a.shaft**2
            + p.carrier_inertia * sum(b * b for b in a.carriers)
            + p.wheel_inertia_kg_m2 * np.dot([1.6, 1, 1, 0.7], x * x)
        )

    assert z.kinetic_j == pytest.approx(energy(w), abs=1e-12)
    assert DT * (z.motor_w - w @ load * p.wheel_radius_m - z.loss_w) == pytest.approx(
        energy(w) - energy(initial) + energy(w - initial), abs=1e-12
    )
    before = energy(w)
    free = replace(p, shaft_damping=0, diff_damping_front=0)
    for _ in range(50):
        w, _, z = Rotation(free, w, DT, 0).finish(np.zeros(4), 0)
    assert z.kinetic_j == pytest.approx(before, abs=1e-12)


@pytest.mark.parametrize("diagonal", [True, False])
def test_lift(diagonal):
    cars = [VehicleModel(replace(P, lock_front=k, lock_rear=k), True) for k in (0, 1)]
    for m in cars:
        m.bench_normals = (0, 7, 7, 0) if diagonal else (0, 7, 3.5, 3.5)
    for _ in range(100):
        a, b = [m.step_torque(DT, 0.02, 0) for m in cars]
        for c in a.contacts + b.contacts:
            if not c.normal:
                assert c.fx == c.fy == 0
        assert b.driveline.speeds.modes == (0, 0)
        assert a.driveline.outputs[0] == pytest.approx(
            a.driveline.outputs[1], abs=1e-10
        )
    assert a.contacts[0].omega > a.contacts[1].omega
    assert b.driveline.outputs[1] > b.driveline.outputs[0]
    assert b.speed > a.speed
    if not diagonal:
        assert a.driveline.inputs[1] > a.driveline.inputs[0] > 0
    else:
        assert a.contacts[3].omega > a.contacts[2].omega


def test_split_mirror():
    a, b, c = [VehicleModel(P, True) for _ in range(3)]
    a.local_mu = (0.05, 0.8, 0.05, 0.8)
    b.local_mu = (0.8, 0.05, 0.8, 0.05)
    c.local_mu = (0.05, 0.05, 0.8, 0.8)
    for _ in range(100):
        l = a.step_torque(DT, 0.03, 0.2)
        r = b.step_torque(DT, 0.03, -0.2)
        z = c.step_torque(DT, 0.03, 0).driveline
        assert l.yaw_rate == pytest.approx(-r.yaw_rate, abs=1e-9)
        assert l.driveline.speeds.modes == pytest.approx(
            -np.array(r.driveline.speeds.modes), abs=1e-9
        )
    assert z.front_share < 0.3


@pytest.mark.parametrize("rear", [38, 39])
def test_esc(rear):
    p = replace(P, rear_ring_teeth=rear)
    c = replace(catalog_vesc(p), source="bench")
    for bad in (replace(c, pole_pairs=2), replace(c, gear_ratio=18)):
        with pytest.raises(ValueError):
            VehicleModel(p, True, vesc=bad)
    m = VehicleModel(p, True, vesc=c)
    with pytest.raises(ValueError):
        m.step_torque(DT, 1, 0)
    erpm = 0
    for _ in range(40):
        m.vesc.command(3)
        o = m.step(DT, 0, 0)
        assert m.vesc.last.erpm == pytest.approx(erpm, abs=1e-8)
        assert o.driveline.motor_nm == pytest.approx(m.vesc.last.motor_nm, abs=1e-9)
        erpm = o.driveline.speeds.erpm
        assert m.step(0, 0, 0).wheel_speed == pytest.approx(
            erpm * math.pi / 30 / G.ratio * p.wheel_radius_m
        )
    assert erpm > 0
    m.reset()
    assert m.state.omega == (0,) * 4


@pytest.mark.skipif(not find_sim_host(), reason="sim_host missing")
def test_hsp_closed_loop():
    with ClosedLoopSim(
        find_sim_host(),
        P,
        dynamic=True,
        vesc=catalog_vesc(P),
        physics_dt_us=2000,
        sensor_noise=False,
    ) as sim:
        sim.wait_boot_calibration()
        sim.run(220, rc_throttle=0.5, rc_steering=0.2)
        assert sim.model.state.v > 0 and sim.last_out.driveline.speeds.erpm > 0


@pytest.mark.parametrize("road", [False, True])
@pytest.mark.parametrize("case", ["circle", "recovery"])
def test_tires(case, road):
    for i, (m, o) in enumerate(maneuver(case, road)):
        z = o.driveline
        assert z.ratio == G.ratio and abs(z.speeds.mismatch) < 1e-9
        if case == "circle" and i > 600:
            assert z.branch_w[0] < 0 < z.branch_w[1]
            assert (
                min(c.kappa for c in o.contacts) < 0 < max(c.kappa for c in o.contacts)
            )
    if case == "recovery":
        assert abs(m.state.vy) + abs(m.state.r) < 0.01 and m.state.v > 1


def test_cycle():
    for i, (m, o) in enumerate(maneuver("cycle")):
        z = o.driveline
        assert z.loss_w >= 0 and math.isfinite(z.kinetic_j)
        assert z.speeds.modes == pytest.approx([0, 0], abs=1e-9)
        if i == 224:
            top = o.speed
        if i == 324:
            assert 0 < o.speed < top
        if i == 350:
            assert z.motor_w < 0
    assert o.speed < 0 and z.speeds.erpm < 0


def test_convergence():
    for dt in [0.0005, 0.001, 0.002, 0.005]:
        peak = 0
        for m, o in maneuver("smooth", dt=dt):
            peak = max(peak, o.driveline.speeds.erpm)
        if dt == 0.0005:
            ref = m.state.v, peak
        assert (m.state.v, peak) == pytest.approx(ref, rel=0.02)
