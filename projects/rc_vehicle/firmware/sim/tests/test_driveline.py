"""LOS-593 — independent shaft fixtures and full double-track maneuvers."""

import math
from dataclasses import replace

import numpy as np
import pytest

from simlib import (
    ClosedLoopSim,
    VehicleModel,
    find_sim_host,
    get_profile,
    load_profile,
    save_profile,
)
from simlib import four_wheel as fw
from simlib.driveline import Gears, Rotation, catalog_vesc, common_inertia, speeds
from simlib.vesc_config import HIMOTO_SIL

P = get_profile("himoto_sct16_catalog")
G = Gears.from_params(P)
IDEAL = replace(P, shaft_damping=0)
W = (20.0, 40.0, 25.0, 35.0)
DT = 0.002


def test_catalog(tmp_path):
    path = tmp_path / "himoto.json"
    save_profile(P, path)
    assert load_profile(path) == P
    assert G.ratio == pytest.approx(1950 / 176, rel=1e-12)
    carrier = 18954 * math.pi / 60 / G.ratio
    z = speeds(G, [carrier] * 4)
    assert z.erpm == pytest.approx(18954)
    assert np.array([z.motor, z.shaft, z.carriers[0]]) * 30 / math.pi == pytest.approx(
        [9477, 3032.64, 855.36], rel=1e-5
    )
    assert carrier * P.wheel_radius_m == pytest.approx(3.31420, rel=1e-5)
    for k, v in [
        ("pinion_teeth", 0),
        ("drive_teeth", 10.1),
        ("ring_teeth", False),
        ("spur_teeth", -1),
        ("shaft_damping", math.inf),
        ("rotor_inertia", -1),
        ("carrier_inertia", math.nan),
        ("front_radius_scale", 0),
        ("diff_damping_rear", -1),
        ("four_wheel", 0),
        ("wheel_inertia_kg_m2", 0),
        ("drag_coeff", 0.1),
        ("longitudinal_ns_m", 0),
    ]:
        with pytest.raises(ValueError):
            replace(P, **{k: v})
    c = catalog_vesc(P)
    for bad in (
        HIMOTO_SIL,
        replace(c, gear_ratio=8),
        replace(c, pole_pairs=3),
        replace(c, efficiency=0.9),
    ):
        with pytest.raises(ValueError):
            VehicleModel(P, True, vesc=bad)


@pytest.mark.parametrize("sign", [-1, 0, 1])
def test_kinematics_and_zero_step(sign):
    z = speeds(G, np.array(W) * sign)
    assert z.carriers == (30 * sign,) * 2
    assert z.motor == pytest.approx(sign * 332.386364)
    assert z.shaft == pytest.approx(sign * 106.363636)
    assert speeds(G, (0, 60, 30, 30)).carriers == (30, 30)
    assert speeds(G, (10, -10, -20, 20)).motor == 0
    m = VehicleModel(replace(P, drive_front_share=1), True)
    m.state.omega = z.wheels
    m.state.v = 0.037 * 30 * sign
    before = replace(m.state)
    o = m.step(0, 1, 1)
    assert m.state == before and o.wheel_speed == pytest.approx(m.state.v)
    assert abs(o.slip_ratio) < 1e-10
    m.state.omega = (20, 40, 30, 50)
    for dt in (0, DT):
        with pytest.raises(ValueError, match="Incompatible"):
            m.step(dt, 0, 0)


def fixture(p, omega, motor, side):
    r = Rotation(p, omega, DT, motor * G.ratio)
    w, output, info = r.finish(np.array(side) / p.wheel_radius_m, 0)
    assert w == pytest.approx(omega, abs=1e-10)
    assert output == pytest.approx(side, abs=1e-10)
    assert info.residual < 1e-10
    assert info.motor_w == pytest.approx(np.dot(w, output) + info.loss_w, abs=1e-9)
    return info


def test_stationary_power():
    motor = 0.02
    total = G.ratio * motor
    z = fixture(IDEAL, W, motor, [total / 4] * 4)
    assert z.outputs == pytest.approx([0.05539773] * 4, rel=1e-5)
    assert z.motor_w == pytest.approx(6.64772727, rel=1e-9)
    assert z.inputs == pytest.approx([0.03125] * 2)
    z = fixture(IDEAL, W, motor, [0.03, 0.03, (total - 0.06) / 2, (total - 0.06) / 2])
    assert z.inputs == pytest.approx([0.06 / G.final, (total - 0.06) / G.final])
    assert z.front_share == pytest.approx(0.06 / total)
    z = fixture(IDEAL, W, 0, [0.025, 0.025, -0.025, -0.025])
    assert z.front_share is None
    assert z.circulating_w == pytest.approx(1.5)
    assert sum(z.branch_w) == pytest.approx(0, abs=1e-10)
    assert z.reaction == pytest.approx(0.05 / G.final)
    assert fixture(
        IDEAL, W, 0.1 / G.ratio, [0.075, 0.075, -0.025, -0.025]
    ).front_share == pytest.approx(1.5)


@pytest.mark.parametrize("sign", [1, -1])
def test_diff_loss(sign):
    p = replace(IDEAL, diff_damping_front=0.001)
    z = fixture(
        p,
        (30 + 10 * sign, 30 - 10 * sign, 30, 30),
        0.1 / G.ratio,
        [0.05 - 0.02 * sign, 0.05 + 0.02 * sign, 0, 0],
    )
    assert z.loss_w == pytest.approx(0.4)
    assert z.motor_w == pytest.approx(3.0)
    assert np.dot(z.speeds.wheels, z.outputs) == pytest.approx(2.6)


@pytest.mark.parametrize("loss", [0.0, 0.0001])
def test_coast(loss):
    p = replace(P, shaft_damping=loss, diff_damping_rear=loss, diff_damping_front=loss)
    omega = W
    initial = 0.5 * (p.wheel_inertia_kg_m2 * np.dot(W, W) + common_inertia(p) * 900)
    energy = initial
    for _ in range(100):
        omega, _, z = Rotation(p, omega, DT, 0).finish(np.zeros(4), 0)
        assert z.kinetic_j <= energy + 1e-12 and z.loss_w >= 0
        energy = z.kinetic_j
    if loss:
        assert energy < initial
    else:
        assert energy == pytest.approx(initial, abs=1e-10)


def test_order_and_pure_rolling():
    m = VehicleModel(P, True)

    def solve(order):
        def pick(xs):
            return tuple(xs[i] for i in order)

        return fw.solve(
            P,
            DT,
            pick(fw.geometry(P, 0.2)),
            pick(W),
            pick((0.01, 0.8, 0.2, 0.4)),
            (1, 0.05, 0.3),
            0.15,
            0,
            (0, 0),
            m._axle_loads,
        )

    a = solve(range(4))
    b = solve([2, 0, 3, 1])
    assert a.wrench == pytest.approx(b.wrench, abs=1e-9)
    assert a.driveline.outputs == pytest.approx(b.driveline.outputs, abs=1e-9)
    r = Rotation(IDEAL, W, DT, 0)
    fx = r.contact(np.array(W) * 0.037, np.full(4, np.inf))
    assert fx == pytest.approx([0] * 4, abs=1e-10)
    assert [fw.slip(i * 0.037, i * 0.037) for i in W] == [0] * 4


def check(m, o):
    assert o.residual <= 1e-9 and o.evaluations < 600
    for _, leaf in o.substeps or ((DT, o),):
        z = leaf.driveline
        assert abs(z.speeds.mismatch) < 1e-7
        assert z.residual < 1e-9 and z.loss_w >= 0
        assert z.outputs[0] == pytest.approx(z.outputs[1], abs=1e-9)
        assert z.outputs[2] == pytest.approx(z.outputs[3], abs=1e-9)
        for c in leaf.contacts:
            assert math.hypot(c.fx, c.fy) <= c.mu * c.normal + 1e-8
            assert c.fx * c.slip_speed >= -1e-10
            assert math.isfinite(c.omega)
    assert o.wheel_speed == pytest.approx(
        m.p.wheel_radius_m * o.driveline.speeds.carriers[0]
    )


@pytest.mark.parametrize("weights", [(0, 2, 1, 1), (0, 0, 2, 2), (0, 2, 2, 0)])
def test_lift(weights):
    m = VehicleModel(IDEAL, True)
    m.bench_normals = tuple(x * P.mass * P.gravity_ms2 / 4 for x in weights)
    o = m.step(DT, 0.5, 0)
    assert o.contacts[0].torque > 0
    for _ in range(149):
        old = m.state.omega
        o = m.step(DT, 0.5, 0)
        check(m, o)
        for c, w in zip(o.contacts, old, strict=True):
            assert c.torque - c.fx * 0.037 == pytest.approx(
                P.wheel_inertia_kg_m2 * (c.omega - w) / DT, abs=1e-9
            )
            if c.normal == 0:
                assert c.fx == c.fy == 0
    if weights[3]:
        assert o.driveline.front_share < 0.3
    m.bench_normals = None
    for _ in range(40):
        check(m, m.step(DT, 0.5, 0))
    assert min(c.normal for c in m.step(DT, 0.5, 0).contacts) > 0


def test_front_rear_ice():
    for mu in ((0.1, 0.1, 0.8, 0.8), (0.8, 0.8, 0.1, 0.1), (0.1, 0.8, 0.1, 0.8)):
        a, b = [VehicleModel(replace(IDEAL, drive_front_share=x), True) for x in (0, 1)]
        for m in (a, b):
            m.local_mu = mu
        for _ in range(100):
            o = a.step(DT, 0.9, 0.03)
            check(a, o)
            r = b.step(DT, 0.9, 0.03)
            assert o == r
        if mu[0] != mu[2]:
            assert (o.driveline.front_share > 0.5) == (mu[0] > mu[2])


def moving(p=P):
    m = VehicleModel(p, True)
    m.state.v = 2
    m.state.omega = (2 / 0.037,) * 4
    return m


@pytest.mark.parametrize("dt", [0.001, 0.002, 0.005])
def test_corner(dt):
    a, b = moving(), moving()
    for i in range(round(0.45 / dt)):
        steer = min(0.6, i * dt * 2)
        throttle = 0 if i * dt < 0.3 else -0.4
        o = a.step(dt, throttle, steer)
        r = b.step(dt, throttle, -steer)
        check(a, o)
        assert o.yaw_rate == pytest.approx(-r.yaw_rate, abs=1e-9)
        assert a.state.omega == pytest.approx(
            [b.state.omega[j] for j in (1, 0, 3, 2)], abs=1e-8
        )
    assert o.long_accel < 0 and o.yaw_rate > 0
    assert max(abs(c.kappa) for c in o.contacts) > 1e-4


def test_radius_experiment_unlimited():
    m = moving(replace(IDEAL, front_radius_scale=1.02, tire_mu=0))
    for _ in range(30):
        o = m.step(0.002, 0, 0)
    assert o.driveline.circulating_w > 0
    assert o.contacts[0].slip_speed > 0 > o.contacts[-1].slip_speed
    assert o.speed < 2


def test_motor_once_and_reset():
    m = VehicleModel(
        P,
        True,
        vesc=replace(catalog_vesc(P), source="bench", charge_a=2, wheels_up=True),
    )
    for _ in range(10):
        o = m.step(DT, 0, 0)
        assert o.speed == o.wheel_speed == 0
    for amps, brake in [(3, False), (3, True), (-3, False)]:
        for _ in range(100):
            old = m.state.omega[0]
            m.vesc.command(amps, brake=brake)
            o = m.step(DT, 0, 0)
            point = m.vesc.last
            assert point.erpm == pytest.approx(old * G.ratio * 60 / math.pi, abs=1e-7)
            assert o.driveline.motor_nm == pytest.approx(point.motor_nm, abs=1e-10)
            assert o.driveline.shaft_nm == pytest.approx(
                point.motor_nm * G.primary, abs=1e-10
            )
            assert o.speed == 0 and o.driveline.speed_error == pytest.approx(
                o.wheel_speed
            )
            if brake:
                assert point.shaft_w <= 1e-10
    assert m.vesc.time_us == 620000 and o.wheel_speed < 0
    m.reset()
    assert m.vesc.time_us == 0 and m.state.omega == (0,) * 4


@pytest.mark.skipif(not find_sim_host(), reason="sim_host missing")
def test_closed_loop():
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


def test_slick_front_replay():
    cars = [
        moving(
            replace(
                P,
                shaft_4wd=flag,
                shaft_damping=0,
                rotor_inertia=0,
                shaft_inertia=0,
                carrier_inertia=0,
            )
        )
        for flag in (1, 0)
    ]
    for i in range(450):
        for m in cars:
            m.local_mu = (0.1, 0.1, 0.8, 0.8) if 100 <= i < 300 else None
            m.step(0.002, 0.8, 0)
        if i == 250:
            assert cars[0].state.v > cars[1].state.v
            assert cars[1].state.omega[0] > 2 * cars[0].state.omega[0]


def test_bump_and_esc_clock():
    from simlib.suspension import bump

    p = replace(
        P,
        suspension=1,
        lateral_load_transfer=0,
        Ixx_s=0.004,
        Iyy_s=0.008,
        unsprung_mass_front=0.04,
        unsprung_mass_rear=0.04,
        ks_front=950,
        ks_rear=950,
        cs_front=4,
        cs_rear=4,
        kt_front=5000,
        kt_rear=5000,
        bump_front=0.01,
        bump_rear=0.01,
        droop_front=0.01,
        droop_rear=0.01,
    )
    m = VehicleModel(
        p,
        True,
        vesc=catalog_vesc(p),
        road=lambda x, y, t, i: bump(x - 0.3, 0.007) if y > 0 else 0.0,
    )
    m.state.v = 2.0
    m.state.omega = (2 / 0.037,) * 4
    lifted = False
    for _ in range(220):
        o = m.step(0.002, 0, 0)
        check(m, o)
        for _, leaf in o.substeps:
            if min(leaf.vertical.normals) == 0:
                lifted = True
                for c in leaf.contacts:
                    if not c.normal:
                        assert c.fx == c.fy == 0
    assert lifted
    assert m.vesc.time_us == 440000
    assert m.motion.time == pytest.approx(0.44)
    assert min(o.vertical.normals) > 0


def test_dynamic_work():
    p = replace(P, diff_damping_front=0.0002, diff_damping_rear=0.0001)
    for sign in (-1, 1):
        for torque in (-0.22, 0.22):
            r = Rotation(p, np.array(W) * sign, DT, torque)
            load = np.array([0.3, -1, 0.4, 0.7])
            w, _, z = r.finish(load, 0)
            # Backward Euler takes a nonnegative numerical energy increment.
            dq = (
                np.array([z.speeds.carriers[0], *(np.array(z.speeds.delta) / 2)])
                - r.initial
            )
            energy = 0.5 * r.mass @ np.square(r.initial)
            work = DT * (z.motor_w - z.loss_w - w @ (load * r.radius))
            assert work == pytest.approx(
                z.kinetic_j - energy + 0.5 * r.mass @ np.square(dq), abs=1e-12
            )
            assert abs(z.speeds.mismatch) < 1e-9


def test_free_turn_vs_shaft_and_convergence():
    def turn(p, dt):
        m = moving(p)
        for i in range(round(0.5 / dt)):
            o = m.step(dt, 0, 0.6 * min(i * dt / 0.3, 1))
        return o

    free = turn(replace(IDEAL, shaft_4wd=0), 0.002)
    assert (
        abs(
            sum(c.omega for c in free.contacts[:2])
            - sum(c.omega for c in free.contacts[2:])
        )
        > 0.1
    )
    ref = turn(IDEAL, 0.001)
    assert ref.driveline.circulating_w > 0
    assert ref.yaw_rate < free.yaw_rate
    for dt in (0.002, 0.005):
        z = turn(IDEAL, dt)
        assert z.speed == pytest.approx(ref.speed, rel=0.01)
        assert z.yaw_rate == pytest.approx(ref.yaw_rate, rel=0.01)


@pytest.mark.parametrize("shaft", [0, 1])
@pytest.mark.parametrize("direction", [-1, 1])
def test_reference_radius_telemetry(shaft, direction):
    p = replace(IDEAL, shaft_4wd=shaft, front_radius_scale=1.02, drive_front_share=0.7)
    m = moving(p)
    m.state.v *= direction
    m.state.omega = tuple(w * direction for w in m.state.omega)
    o = m.step(DT, 0, 0)
    query = m.step(0, 0, 0)
    assert o.wheel_speed == query.wheel_speed == m.state.wheel_v
    assert o.slip_ratio == pytest.approx(query.slip_ratio, abs=1e-12)
    if shaft:
        assert o.driveline.speed_error == pytest.approx(
            o.wheel_speed - o.speed, abs=1e-12
        )
        assert o.wheel_speed == pytest.approx(
            p.wheel_radius_m * o.driveline.speeds.carriers[0]
        )
    for i, c in enumerate(o.contacts):
        assert c.u == pytest.approx(c.omega * p.wheel_radius_m * (1.02 if i < 2 else 1))
        assert c.kappa == pytest.approx(fw.slip(c.u, c.vx))
